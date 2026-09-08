-- =============================================================================
-- 0012 - company_users and platform_admins
-- =============================================================================
-- TWO CREDENTIAL TYPES, FOR TWO DIFFERENT AUDIENCES
--
-- company_api_keys authenticate MACHINES: an HR system calling the API. They are
-- long-lived, shared within a company, and identify no individual.
--
-- company_users authenticate PEOPLE: someone signing in to a dashboard. A person
-- needs a credential they can rotate, that expires, that can be revoked without
-- breaking an integration, and that identifies *them* - because audit_log.actor_id
-- is supposed to name who did something, and a shared API key cannot.
--
-- Putting a person on an API key would mean pasting a permanent secret into a
-- browser, where any XSS can read it and nobody can rotate it.
--
-- THIRD TABLE: platform_admins
--
-- Verifying a company is the most privileged action in this system - it is what
-- allows a company to receive employees' documents at all. It therefore does NOT
-- live on company_users as a flag: a flag means a single compromised tenant
-- account can escalate into platform-wide control. A separate table means no
-- tenant credential can ever reach it, and each admin is individually named in
-- the audit trail.
-- =============================================================================

DO $$ BEGIN
    CREATE TYPE public.company_user_role AS ENUM (
        'owner',    -- registered the company; can manage users and keys
        'admin',    -- can manage transfers and keys
        'member'    -- can raise and view transfers
    );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;


-- -----------------------------------------------------------------------------
-- company_users
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS public.company_users (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id      uuid NOT NULL
                    REFERENCES public.companies (id) ON DELETE CASCADE,

    email           text NOT NULL,
    full_name       text NOT NULL,
    -- Argon2id digest. The same format constraint as company_api_keys, so a
    -- plaintext password written here is a constraint violation, not a breach.
    password_hash   text NOT NULL,
    role            public.company_user_role NOT NULL DEFAULT 'member',

    -- --- Sign-in state ------------------------------------------------------
    last_login_at   timestamptz,
    -- Consecutive failures. Reset on success; drives the lockout below.
    failed_attempts smallint NOT NULL DEFAULT 0,
    -- Set when failures exceed the threshold. A temporary lock, unlike the
    -- consent OTP's permanent one: a password is a credential the person is
    -- expected to retry, not a single-use code.
    locked_until    timestamptz,

    -- Set when the person has confirmed control of the address.
    email_verified_at timestamptz,
    -- Set to disable an account without deleting it, so the audit trail keeps
    -- resolving actor_id to a real row.
    disabled_at     timestamptz,
    disabled_reason text,

    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT company_users_email_format
        CHECK (email ~ '^[^@[:space:]]+@[^@[:space:]]+\.[a-z]{2,}$'),
    CONSTRAINT company_users_email_lowercase
        CHECK (email = lower(email)),
    CONSTRAINT company_users_full_name_len
        CHECK (char_length(full_name) BETWEEN 1 AND 200),
    CONSTRAINT company_users_password_hash_format
        CHECK (password_hash ~ '^\$(2[aby]|argon2i?d?)\$'),
    CONSTRAINT company_users_failed_attempts_sane
        CHECK (failed_attempts >= 0 AND failed_attempts <= 100),
    CONSTRAINT company_users_disabled_reason_len
        CHECK (disabled_reason IS NULL OR char_length(disabled_reason) <= 200)
);

-- One account per address, globally. A person belongs to one company here; if
-- they move employers they get a new account, which keeps the audit trail
-- unambiguous about which company they were acting for.
CREATE UNIQUE INDEX IF NOT EXISTS company_users_email_key
    ON public.company_users (email);
CREATE INDEX IF NOT EXISTS company_users_company_idx
    ON public.company_users (company_id);
CREATE INDEX IF NOT EXISTS company_users_active_idx
    ON public.company_users (company_id) WHERE disabled_at IS NULL;

DROP TRIGGER IF EXISTS company_users_set_updated_at ON public.company_users;
CREATE TRIGGER company_users_set_updated_at
    BEFORE UPDATE ON public.company_users
    FOR EACH ROW EXECUTE FUNCTION public.tg_set_updated_at();

COMMENT ON TABLE public.company_users IS
    'People who sign in on behalf of a company. Machines use company_api_keys.';


-- -----------------------------------------------------------------------------
-- platform_admins
-- -----------------------------------------------------------------------------
-- Deliberately NOT linked to companies. An admin is an operator of the platform,
-- not a member of any tenant, and no tenant row can grant admin rights.

CREATE TABLE IF NOT EXISTS public.platform_admins (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    email           text NOT NULL,
    full_name       text NOT NULL,
    password_hash   text NOT NULL,

    last_login_at   timestamptz,
    failed_attempts smallint NOT NULL DEFAULT 0,
    locked_until    timestamptz,

    disabled_at     timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT platform_admins_email_format
        CHECK (email ~ '^[^@[:space:]]+@[^@[:space:]]+\.[a-z]{2,}$'),
    CONSTRAINT platform_admins_email_lowercase
        CHECK (email = lower(email)),
    CONSTRAINT platform_admins_full_name_len
        CHECK (char_length(full_name) BETWEEN 1 AND 200),
    CONSTRAINT platform_admins_password_hash_format
        CHECK (password_hash ~ '^\$(2[aby]|argon2i?d?)\$'),
    CONSTRAINT platform_admins_failed_attempts_sane
        CHECK (failed_attempts >= 0 AND failed_attempts <= 100)
);

CREATE UNIQUE INDEX IF NOT EXISTS platform_admins_email_key
    ON public.platform_admins (email);

DROP TRIGGER IF EXISTS platform_admins_set_updated_at ON public.platform_admins;
CREATE TRIGGER platform_admins_set_updated_at
    BEFORE UPDATE ON public.platform_admins
    FOR EACH ROW EXECUTE FUNCTION public.tg_set_updated_at();

COMMENT ON TABLE public.platform_admins IS
    'Platform operators who verify companies. No tenant credential can reach this.';


-- -----------------------------------------------------------------------------
-- company_verification_decisions
-- -----------------------------------------------------------------------------
-- An append-only record of every approval and rejection, with the admin who made
-- it and, for a rejection, a written reason. companies.status alone records the
-- current state; this records who decided, when, and why - which is what an
-- audit or a dispute actually needs.

CREATE TABLE IF NOT EXISTS public.company_verification_decisions (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id      uuid NOT NULL
                    REFERENCES public.companies (id) ON DELETE CASCADE,
    admin_id        uuid NOT NULL
                    REFERENCES public.platform_admins (id) ON DELETE RESTRICT,

    decision        text NOT NULL,
    -- Mandatory on rejection: "we said no" without a reason is not reviewable,
    -- and the company cannot act on it.
    reason          text,
    -- What the admin checked, e.g. {"cin_verified": true, "source": "MCA"}.
    evidence        jsonb NOT NULL DEFAULT '{}'::jsonb,

    decided_at      timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT cvd_decision_allowed
        CHECK (decision IN ('approved', 'rejected', 'suspended', 'reinstated')),
    CONSTRAINT cvd_reason_required_on_refusal
        CHECK (decision NOT IN ('rejected', 'suspended')
               OR (reason IS NOT NULL AND char_length(reason) BETWEEN 10 AND 1000)),
    CONSTRAINT cvd_reason_len
        CHECK (reason IS NULL OR char_length(reason) <= 1000),
    CONSTRAINT cvd_evidence_is_object
        CHECK (jsonb_typeof(evidence) = 'object')
);

CREATE INDEX IF NOT EXISTS cvd_company_idx
    ON public.company_verification_decisions (company_id, decided_at DESC);
CREATE INDEX IF NOT EXISTS cvd_admin_idx
    ON public.company_verification_decisions (admin_id, decided_at DESC);

-- A decision is a record of something that happened, so it is append-only.
DROP TRIGGER IF EXISTS cvd_no_mutation ON public.company_verification_decisions;
CREATE TRIGGER cvd_no_mutation
    BEFORE UPDATE OR DELETE ON public.company_verification_decisions
    FOR EACH ROW EXECUTE FUNCTION public.tg_reject_mutation();

COMMENT ON TABLE public.company_verification_decisions IS
    'Append-only record of who approved or rejected each company, and why.';


-- -----------------------------------------------------------------------------
-- Same lockdown posture as every other table (see 0007)
-- -----------------------------------------------------------------------------

ALTER TABLE public.company_users ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.company_users FORCE  ROW LEVEL SECURITY;
ALTER TABLE public.platform_admins ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.platform_admins FORCE  ROW LEVEL SECURITY;
ALTER TABLE public.company_verification_decisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.company_verification_decisions FORCE  ROW LEVEL SECURITY;
-- No policies: deny by default, service-role only.

REVOKE ALL ON public.company_users, public.platform_admins,
              public.company_verification_decisions
    FROM PUBLIC, anon, authenticated;

GRANT SELECT, INSERT, UPDATE, DELETE ON public.company_users    TO service_role;
GRANT SELECT, INSERT, UPDATE          ON public.platform_admins TO service_role;
-- Append-only: no UPDATE, no DELETE.
GRANT SELECT, INSERT ON public.company_verification_decisions TO service_role;
