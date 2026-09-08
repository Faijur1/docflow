-- =============================================================================
-- 0008 - consent_tokens
-- =============================================================================
-- WHY THIS TABLE EXISTS SEPARATELY FROM consents
--
-- `consents` is append-only: it records completed, immutable evidence. But the
-- journey from "the employee was asked" to "the employee decided" is inherently
-- mutable - OTPs get sent and resent, attempts accumulate, tokens expire and are
-- consumed. That state cannot live in an append-only table.
--
-- So this is the staging area. Nothing here is evidence. The evidence is the
-- immutable consents row this table eventually produces. A row here may be
-- freely updated and may be purged after it expires; a consents row may never
-- be touched again.
--
-- SECRETS: neither the consent token nor the OTP is stored in plaintext.
--   * token_hash - SHA-256 of a 256-bit random token. A plain hash is correct
--     here: the input has far too much entropy to brute-force, so a slow hash
--     would buy nothing and cost latency on every request.
--   * otp_hash - HMAC-SHA256, keyed with a server-side pepper. A 6-digit OTP
--     has only 10^6 possibilities, so a plain (or even slow) hash is
--     brute-forceable offline from a database dump. The HMAC key lives outside
--     the database, so a database-only compromise cannot attack it at all.
-- =============================================================================

DO $$ BEGIN
    CREATE TYPE public.consent_token_purpose AS ENUM ('grant', 'withdrawal');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    CREATE TYPE public.otp_channel AS ENUM ('email', 'sms');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS public.consent_tokens (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    transfer_id         uuid NOT NULL
                        REFERENCES public.transfers (id) ON DELETE CASCADE,
    employee_ref_id     uuid NOT NULL
                        REFERENCES public.employees_ref (id) ON DELETE CASCADE,

    -- Whether this token authorises granting consent or withdrawing it.
    purpose             public.consent_token_purpose NOT NULL DEFAULT 'grant',

    -- SHA-256 hex of the token handed to the employee. Uniquely indexed so
    -- lookup is a single index probe rather than a scan.
    token_hash          text NOT NULL,

    -- --- OTP state ----------------------------------------------------------
    otp_hash            text,
    otp_channel         public.otp_channel,
    otp_sent_at         timestamptz,
    otp_expires_at      timestamptz,
    -- Failed verification attempts. At the application limit the token is
    -- invalidated permanently rather than merely throttled.
    otp_attempts        smallint NOT NULL DEFAULT 0,
    otp_sends           smallint NOT NULL DEFAULT 0,

    -- --- Lifecycle ----------------------------------------------------------
    expires_at          timestamptz NOT NULL,
    -- Set the moment the token is spent. Consumption is atomic and one-way,
    -- so a replayed request cannot produce a second consent record.
    consumed_at         timestamptz,
    -- Set when the token is killed early: too many attempts, superseded,
    -- declined, or cancelled.
    invalidated_at      timestamptz,
    invalidation_reason text,

    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT consent_tokens_token_hash_format
        CHECK (token_hash ~ '^[a-f0-9]{64}$'),
    CONSTRAINT consent_tokens_otp_hash_format
        CHECK (otp_hash IS NULL OR otp_hash ~ '^[a-f0-9]{64}$'),
    CONSTRAINT consent_tokens_attempts_sane
        CHECK (otp_attempts >= 0 AND otp_attempts <= 100),
    CONSTRAINT consent_tokens_sends_sane
        CHECK (otp_sends >= 0 AND otp_sends <= 100),
    CONSTRAINT consent_tokens_expiry_after_creation
        CHECK (expires_at > created_at),
    -- An OTP that exists must have a channel and an expiry: a live OTP with no
    -- deadline would never age out.
    CONSTRAINT consent_tokens_otp_complete
        CHECK (otp_hash IS NULL
               OR (otp_channel IS NOT NULL AND otp_expires_at IS NOT NULL)),
    CONSTRAINT consent_tokens_invalidation_reason_len
        CHECK (invalidation_reason IS NULL
               OR char_length(invalidation_reason) <= 200),
    -- A token cannot be both spent and killed.
    CONSTRAINT consent_tokens_terminal_state_exclusive
        CHECK (consumed_at IS NULL OR invalidated_at IS NULL)
);

CREATE UNIQUE INDEX IF NOT EXISTS consent_tokens_token_hash_key
    ON public.consent_tokens (token_hash);

-- At most one live token per transfer per purpose. Issuing a new one must
-- invalidate the old, which this index enforces rather than trusts.
CREATE UNIQUE INDEX IF NOT EXISTS consent_tokens_one_live_per_transfer
    ON public.consent_tokens (transfer_id, purpose)
    WHERE consumed_at IS NULL AND invalidated_at IS NULL;

CREATE INDEX IF NOT EXISTS consent_tokens_transfer_idx
    ON public.consent_tokens (transfer_id);
CREATE INDEX IF NOT EXISTS consent_tokens_employee_idx
    ON public.consent_tokens (employee_ref_id);
-- Drives the sweep that expires and purges stale tokens.
CREATE INDEX IF NOT EXISTS consent_tokens_expiry_idx
    ON public.consent_tokens (expires_at)
    WHERE consumed_at IS NULL AND invalidated_at IS NULL;

DROP TRIGGER IF EXISTS consent_tokens_set_updated_at ON public.consent_tokens;
CREATE TRIGGER consent_tokens_set_updated_at
    BEFORE UPDATE ON public.consent_tokens
    FOR EACH ROW EXECUTE FUNCTION public.tg_set_updated_at();


-- -----------------------------------------------------------------------------
-- A consumed token is settled history: freeze it
-- -----------------------------------------------------------------------------
-- Once spent, a token must not be revived, re-pointed, or have its counters
-- rewritten. Only the invalidation fields may still be set, so a spent token
-- can be marked as superseded during cleanup.

CREATE OR REPLACE FUNCTION public.tg_consent_tokens_guard()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $fn$
BEGIN
    IF OLD.consumed_at IS NOT NULL THEN
        IF NEW.consumed_at   IS DISTINCT FROM OLD.consumed_at
        OR NEW.token_hash    IS DISTINCT FROM OLD.token_hash
        OR NEW.otp_hash      IS DISTINCT FROM OLD.otp_hash
        OR NEW.transfer_id   IS DISTINCT FROM OLD.transfer_id
        OR NEW.employee_ref_id IS DISTINCT FROM OLD.employee_ref_id
        OR NEW.purpose       IS DISTINCT FROM OLD.purpose
        OR NEW.otp_attempts  IS DISTINCT FROM OLD.otp_attempts THEN
            RAISE EXCEPTION
                'Consent token % is already consumed and cannot be modified',
                OLD.id
                USING ERRCODE = 'restrict_violation';
        END IF;
    END IF;

    -- The identity of a token is fixed for its whole life.
    IF NEW.token_hash IS DISTINCT FROM OLD.token_hash THEN
        RAISE EXCEPTION 'Consent token hash is immutable (token %)', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;

    RETURN NEW;
END;
$fn$;

DROP TRIGGER IF EXISTS consent_tokens_guard ON public.consent_tokens;
CREATE TRIGGER consent_tokens_guard
    BEFORE UPDATE ON public.consent_tokens
    FOR EACH ROW EXECUTE FUNCTION public.tg_consent_tokens_guard();


-- -----------------------------------------------------------------------------
-- Same lockdown posture as every other table (see 0007)
-- -----------------------------------------------------------------------------
ALTER TABLE public.consent_tokens ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.consent_tokens FORCE  ROW LEVEL SECURITY;
-- No policies: deny by default. Only service_role reaches this data.

REVOKE ALL ON public.consent_tokens FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.consent_tokens TO service_role;

COMMENT ON TABLE public.consent_tokens IS
    'Mutable staging state for the consent flow. Not evidence - consents is.';
COMMENT ON COLUMN public.consent_tokens.otp_hash IS
    'HMAC-SHA256 of the OTP, keyed with a pepper held outside the database.';
