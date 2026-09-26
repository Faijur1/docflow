-- =============================================================================
-- 0020 - company_user_invites
-- =============================================================================
-- WHAT THIS TABLE IS
--
-- The only way a second person gets an account. Registration creates one owner;
-- everyone after that is invited by name, to their own address, with their own
-- password.
--
-- WHY NOT JUST CREATE THE USER AND EMAIL THEM A PASSWORD
--
-- Because company_users.email is globally unique. An account created the moment
-- an invite is sent occupies that address whether or not anybody accepts, and an
-- abandoned invite would permanently block re-inviting the same person. Worse,
-- it would exist with a password somebody else chose.
--
-- So the invite carries the state, and the user row is created in one piece when
-- the invitee has set a password AND proved they still hold the mailbox. Until
-- then nothing occupies the address.
--
-- WHY THE PASSWORD HASH LIVES HERE
--
-- The account does not exist yet, and company_users.password_hash is NOT NULL,
-- so there is nowhere else to put it between "they chose a password" and "they
-- entered the code". It is the same Argon2id digest under the same format
-- constraint, and the row is short-lived: consumed on success, swept afterwards.
--
-- TWO STEPS, NOT ONE
--
-- The link proves someone opened an email that was sent. The OTP proves the
-- mailbox is still theirs at the moment a credential is created - which is the
-- thing actually worth proving, and what lets email_verified_at finally mean
-- something.
-- =============================================================================


CREATE TABLE IF NOT EXISTS public.company_user_invites (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    company_id      uuid NOT NULL
                    REFERENCES public.companies (id) ON DELETE RESTRICT,

    -- Who is being invited. Lower-cased, matching company_users.
    email           text NOT NULL,
    full_name       text NOT NULL,
    role            public.company_user_role NOT NULL DEFAULT 'member',

    -- The branch this person will be scoped to. Nullable because a company
    -- with no branches configured does not need one.
    location_id     uuid REFERENCES public.company_locations (id) ON DELETE RESTRICT,

    -- No foreign key, matching audit_log.actor_id: the record of who invited
    -- whom should survive that person's account being removed.
    invited_by      uuid,

    -- --- The link -----------------------------------------------------------
    token_hash      text NOT NULL,
    expires_at      timestamptz NOT NULL,

    -- --- The password the invitee chose, held until the account is made -----
    password_hash   text,

    -- --- The OTP, mirroring consent_tokens ---------------------------------
    otp_hash        text,
    otp_sent_at     timestamptz,
    otp_expires_at  timestamptz,
    otp_attempts    smallint NOT NULL DEFAULT 0,
    otp_sends       smallint NOT NULL DEFAULT 0,

    -- --- Outcome ------------------------------------------------------------
    consumed_at     timestamptz,
    invalidated_at  timestamptz,
    invalidation_reason text,

    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT company_user_invites_email_format
        CHECK (email ~ '^[^@[:space:]]+@[^@[:space:]]+\.[a-z]{2,}$'),
    CONSTRAINT company_user_invites_email_lowercase
        CHECK (email = lower(email)),
    CONSTRAINT company_user_invites_full_name_len
        CHECK (char_length(full_name) BETWEEN 1 AND 200),
    CONSTRAINT company_user_invites_token_hash_format
        CHECK (token_hash ~ '^[a-f0-9]{64}$'),
    -- The same rule company_users has: a plaintext password written here is a
    -- constraint violation rather than a breach.
    CONSTRAINT company_user_invites_password_hash_format
        CHECK (password_hash IS NULL OR password_hash ~ '^\$(2[aby]|argon2i?d?)\$'),
    CONSTRAINT company_user_invites_otp_hash_format
        CHECK (otp_hash IS NULL OR otp_hash ~ '^[a-f0-9]{64}$'),
    CONSTRAINT company_user_invites_attempts_sane
        CHECK (otp_attempts >= 0 AND otp_attempts <= 100),
    CONSTRAINT company_user_invites_sends_sane
        CHECK (otp_sends >= 0 AND otp_sends <= 100),
    -- An OTP without an expiry is one that never stops being valid.
    CONSTRAINT company_user_invites_otp_complete
        CHECK (otp_hash IS NULL OR otp_expires_at IS NOT NULL),
    -- A code cannot be issued before a password is chosen: the second step
    -- exists to confirm the mailbox at the moment the credential is made, and
    -- an OTP sent earlier would be confirming nothing in particular.
    CONSTRAINT company_user_invites_otp_follows_password
        CHECK (otp_hash IS NULL OR password_hash IS NOT NULL),
    -- Consuming an invite means an account now exists, which cannot have
    -- happened without a password.
    CONSTRAINT company_user_invites_consumed_has_password
        CHECK (consumed_at IS NULL OR password_hash IS NOT NULL),
    CONSTRAINT company_user_invites_invalidation_reason_len
        CHECK (invalidation_reason IS NULL
               OR char_length(invalidation_reason) <= 100)
);


-- At most one live invite per address. A second invitation to the same person
-- supersedes the first rather than leaving two working links, either of which
-- could create the account - and only one of which the inviter remembers.
CREATE UNIQUE INDEX IF NOT EXISTS company_user_invites_one_live
    ON public.company_user_invites (email)
    WHERE consumed_at IS NULL AND invalidated_at IS NULL;

-- Lookup by presented token: the hash, never the token.
CREATE UNIQUE INDEX IF NOT EXISTS company_user_invites_token_key
    ON public.company_user_invites (token_hash);

CREATE INDEX IF NOT EXISTS company_user_invites_company_idx
    ON public.company_user_invites (company_id, created_at DESC);

-- The sweep: expired or finished invites, which hold a password hash and an
-- address and should not be kept once they can do nothing.
CREATE INDEX IF NOT EXISTS company_user_invites_finished_idx
    ON public.company_user_invites (expires_at)
    WHERE consumed_at IS NOT NULL OR invalidated_at IS NOT NULL;


DROP TRIGGER IF EXISTS company_user_invites_set_updated_at
    ON public.company_user_invites;
CREATE TRIGGER company_user_invites_set_updated_at
    BEFORE UPDATE ON public.company_user_invites
    FOR EACH ROW EXECUTE FUNCTION public.tg_set_updated_at();


-- -----------------------------------------------------------------------------
-- An invite's identity is fixed, and it is used once
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.tg_company_user_invites_guard()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $fn$
BEGIN
    -- Who was invited, to which company, under which link. Letting any of
    -- these change would turn an invite addressed to one person into one
    -- addressed to another, after the fact and with the same link.
    IF NEW.token_hash IS DISTINCT FROM OLD.token_hash
    OR NEW.company_id IS DISTINCT FROM OLD.company_id
    OR NEW.email      IS DISTINCT FROM OLD.email THEN
        RAISE EXCEPTION 'Invite % is immutable in its identity', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;

    IF OLD.consumed_at IS NOT NULL
       AND NEW.consumed_at IS DISTINCT FROM OLD.consumed_at THEN
        RAISE EXCEPTION 'Invite % has already been used', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;

    RETURN NEW;
END;
$fn$;

DROP TRIGGER IF EXISTS company_user_invites_guard ON public.company_user_invites;
CREATE TRIGGER company_user_invites_guard
    BEFORE UPDATE ON public.company_user_invites
    FOR EACH ROW EXECUTE FUNCTION public.tg_company_user_invites_guard();


-- -----------------------------------------------------------------------------
-- Same lockdown posture as every other table (see 0007)
-- -----------------------------------------------------------------------------
ALTER TABLE public.company_user_invites ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.company_user_invites FORCE  ROW LEVEL SECURITY;
-- No policies: deny by default.

REVOKE ALL ON public.company_user_invites FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.company_user_invites TO service_role;
-- DELETE is granted here, unlike the tables in 0017 and 0019: a finished
-- invite holds a password hash and an address, and keeping it forever would
-- retain a credential for an account that already exists. A retention sweep
-- removes it. TRUNCATE is still withheld.
REVOKE TRUNCATE ON public.company_user_invites FROM service_role;


COMMENT ON TABLE public.company_user_invites IS
    'Pending invitations. Holds the chosen password until the OTP is accepted, '
    'so no account occupies an address before the person has proved the '
    'mailbox is theirs.';
COMMENT ON COLUMN public.company_user_invites.password_hash IS
    'Argon2id, held only between the invitee choosing a password and the '
    'account being created. Swept once the invite is finished.';
