-- =============================================================================
-- 0002 - companies + company_api_keys
-- =============================================================================
-- A company is a tenant. Every other row in the system traces back to at least
-- one company, and the backend scopes every query by the caller's company_id.
-- =============================================================================

CREATE TABLE IF NOT EXISTS public.companies (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    legal_name          text NOT NULL,
    -- Corporate Identification Number: 21 alphanumeric chars, MCA-issued.
    -- Nullable because a company may register before verification completes.
    cin                 text,
    -- Permanent Account Number: 5 letters, 4 digits, 1 letter.
    pan                 text,
    -- GST Identification Number: 15 chars.
    gstin               text,

    -- Primary administrative contact. Stored lowercase for reliable uniqueness.
    contact_email       text NOT NULL,
    contact_phone       text,

    -- Domain used to auto-associate company users signing up with a work email.
    verified_domain     text,

    status              public.company_status NOT NULL DEFAULT 'pending_verification',
    verified_at         timestamptz,
    -- Free-text reason set when a company is suspended or deactivated.
    status_reason       text,

    -- Base URL of this company's HR system connector, if they expose one.
    hr_system_webhook_url text,

    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),

    -- --- Constraints -------------------------------------------------------
    CONSTRAINT companies_legal_name_len
        CHECK (char_length(legal_name) BETWEEN 2 AND 250),
    CONSTRAINT companies_contact_email_format
        CHECK (contact_email ~ '^[^@[:space:]]+@[^@[:space:]]+\.[a-z]{2,}$'),
    CONSTRAINT companies_contact_email_lowercase
        CHECK (contact_email = lower(contact_email)),
    CONSTRAINT companies_cin_format
        CHECK (cin IS NULL OR cin ~ '^[A-Z0-9]{21}$'),
    CONSTRAINT companies_pan_format
        CHECK (pan IS NULL OR pan ~ '^[A-Z]{5}[0-9]{4}[A-Z]$'),
    CONSTRAINT companies_gstin_format
        CHECK (gstin IS NULL OR gstin ~ '^[0-9]{2}[A-Z0-9]{13}$'),
    CONSTRAINT companies_verified_domain_format
        CHECK (verified_domain IS NULL
               OR verified_domain ~ '^[a-z0-9-]+(\.[a-z0-9-]+)+$'),
    -- Only https for outbound webhooks: transfer payloads must never cross the
    -- network in plaintext.
    CONSTRAINT companies_webhook_https
        CHECK (hr_system_webhook_url IS NULL
               OR hr_system_webhook_url ~ '^https://'),
    -- A verified company must carry a verification timestamp, and vice versa.
    CONSTRAINT companies_verified_consistency
        CHECK ((status = 'verified') = (verified_at IS NOT NULL))
);

-- Uniqueness on identifiers, but only where supplied (partial unique indexes so
-- many companies may sit at NULL during onboarding).
CREATE UNIQUE INDEX IF NOT EXISTS companies_cin_key
    ON public.companies (cin) WHERE cin IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS companies_pan_key
    ON public.companies (pan) WHERE pan IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS companies_gstin_key
    ON public.companies (gstin) WHERE gstin IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS companies_contact_email_key
    ON public.companies (contact_email);
CREATE UNIQUE INDEX IF NOT EXISTS companies_verified_domain_key
    ON public.companies (verified_domain) WHERE verified_domain IS NOT NULL;

CREATE INDEX IF NOT EXISTS companies_status_idx
    ON public.companies (status);

DROP TRIGGER IF EXISTS companies_set_updated_at ON public.companies;
CREATE TRIGGER companies_set_updated_at
    BEFORE UPDATE ON public.companies
    FOR EACH ROW EXECUTE FUNCTION public.tg_set_updated_at();

COMMENT ON TABLE public.companies IS
    'Registered employers (tenants). Verification gates participation in transfers.';


-- -----------------------------------------------------------------------------
-- company_api_keys
-- -----------------------------------------------------------------------------
-- API credentials live in their own table so keys can be rotated and revoked
-- independently, and so the companies table can be read without touching
-- credential material.
--
-- SECURITY: we store ONLY a hash of the key. The plaintext key is shown to the
-- customer exactly once, at creation, and is unrecoverable afterwards. The
-- prefix is a short non-secret fragment used to display and locate the key
-- ("dfk_live_a1b2...") without exposing it.

CREATE TABLE IF NOT EXISTS public.company_api_keys (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id      uuid NOT NULL
                    REFERENCES public.companies (id) ON DELETE CASCADE,

    -- Human label chosen by the customer, e.g. "Payroll integration".
    name            text NOT NULL,
    -- Non-secret display fragment, unique so lookups do not need a table scan.
    key_prefix      text NOT NULL,
    -- Argon2id / bcrypt digest of the full key. Never the key itself.
    key_hash        text NOT NULL,

    -- Coarse-grained capabilities, e.g. {'transfers:read','transfers:write'}.
    scopes          text[] NOT NULL DEFAULT '{}',

    last_used_at    timestamptz,
    expires_at      timestamptz,
    revoked_at      timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT company_api_keys_name_len
        CHECK (char_length(name) BETWEEN 1 AND 100),
    CONSTRAINT company_api_keys_prefix_format
        CHECK (key_prefix ~ '^dfk_(live|test)_[A-Za-z0-9]{8}$'),
    -- Guards against ever writing a raw key into this column by mistake: a
    -- modern password hash always starts with a $-delimited algorithm id.
    CONSTRAINT company_api_keys_hash_format
        CHECK (key_hash ~ '^\$(2[aby]|argon2i?d?)\$'),
    CONSTRAINT company_api_keys_expiry_after_creation
        CHECK (expires_at IS NULL OR expires_at > created_at)
);

CREATE UNIQUE INDEX IF NOT EXISTS company_api_keys_prefix_key
    ON public.company_api_keys (key_prefix);
CREATE INDEX IF NOT EXISTS company_api_keys_company_idx
    ON public.company_api_keys (company_id);
-- Partial index: authentication only ever looks at live keys.
CREATE INDEX IF NOT EXISTS company_api_keys_active_idx
    ON public.company_api_keys (company_id) WHERE revoked_at IS NULL;

COMMENT ON COLUMN public.company_api_keys.key_hash IS
    'Password-hash digest of the API key. The plaintext key is never stored.';
