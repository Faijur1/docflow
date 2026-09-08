-- =============================================================================
-- 0003 - employees_ref
-- =============================================================================
-- DATA MINIMISATION (DPDP Act s.8(2)): this table holds the smallest set of
-- fields that still lets us (a) reach the employee to request consent and
-- (b) let both employers agree they mean the same person.
--
-- Explicitly NOT stored here, ever:
--   * Aadhaar / PAN / passport numbers
--   * bank account or salary figures
--   * home address, date of birth, photographs
--   * any document content whatsoever
--
-- Email and phone ARE stored because consent must be delivered to the employee
-- and, under DPDP, notices must reach the data principal directly. They are
-- accompanied by blind-index hashes so lookup and de-duplication never require
-- scanning plaintext contact details.
-- =============================================================================

CREATE TABLE IF NOT EXISTS public.employees_ref (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    full_name           text NOT NULL,

    email               text NOT NULL,
    -- HMAC-SHA256 of the normalised email, computed in the application with a
    -- server-side pepper. Lets us match an employee across companies without
    -- exposing or indexing the address itself.
    email_hash          text NOT NULL,

    phone               text,
    phone_hash          text,

    -- Employer-side identifier, e.g. payroll number. Meaningful only within the
    -- issuing company, hence the composite uniqueness below.
    employee_code       text,
    -- The company whose records this reference originated from (the former
    -- employer). Retained so we know who asserted this identity.
    source_company_id   uuid NOT NULL
                        REFERENCES public.companies (id) ON DELETE RESTRICT,

    -- Employment window at the source company. Dates only - no salary, no role
    -- history, nothing beyond what an experience letter would confirm.
    employment_start    date,
    employment_end      date,

    -- Set when the employee has proven control of the email/phone at least once.
    identity_verified_at timestamptz,

    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    -- Scheduled erasure date, honouring the DPDP right to erasure and our
    -- retention policy. A sweep job deletes rows past this timestamp.
    purge_after         timestamptz,

    CONSTRAINT employees_ref_full_name_len
        CHECK (char_length(full_name) BETWEEN 1 AND 200),
    CONSTRAINT employees_ref_email_format
        CHECK (email ~ '^[^@[:space:]]+@[^@[:space:]]+\.[a-z]{2,}$'),
    CONSTRAINT employees_ref_email_lowercase
        CHECK (email = lower(email)),
    CONSTRAINT employees_ref_email_hash_format
        CHECK (email_hash ~ '^[a-f0-9]{64}$'),
    CONSTRAINT employees_ref_phone_format
        CHECK (phone IS NULL OR phone ~ '^\+[1-9][0-9]{7,14}$'),  -- E.164
    CONSTRAINT employees_ref_phone_hash_format
        CHECK (phone_hash IS NULL OR phone_hash ~ '^[a-f0-9]{64}$'),
    -- phone and its blind index travel together or not at all.
    CONSTRAINT employees_ref_phone_hash_paired
        CHECK ((phone IS NULL) = (phone_hash IS NULL)),
    CONSTRAINT employees_ref_employment_window
        CHECK (employment_end IS NULL
               OR employment_start IS NULL
               OR employment_end >= employment_start),
    CONSTRAINT employees_ref_employee_code_len
        CHECK (employee_code IS NULL OR char_length(employee_code) <= 64)
);

-- One reference row per person per source company. Two different employers may
-- each hold their own reference for the same human being; they are correlated
-- through email_hash, not merged.
CREATE UNIQUE INDEX IF NOT EXISTS employees_ref_source_email_key
    ON public.employees_ref (source_company_id, email_hash);

CREATE UNIQUE INDEX IF NOT EXISTS employees_ref_source_code_key
    ON public.employees_ref (source_company_id, employee_code)
    WHERE employee_code IS NOT NULL;

-- Cross-company lookup by blind index.
CREATE INDEX IF NOT EXISTS employees_ref_email_hash_idx
    ON public.employees_ref (email_hash);
CREATE INDEX IF NOT EXISTS employees_ref_phone_hash_idx
    ON public.employees_ref (phone_hash) WHERE phone_hash IS NOT NULL;
-- Drives the retention sweep.
CREATE INDEX IF NOT EXISTS employees_ref_purge_idx
    ON public.employees_ref (purge_after) WHERE purge_after IS NOT NULL;

DROP TRIGGER IF EXISTS employees_ref_set_updated_at ON public.employees_ref;
CREATE TRIGGER employees_ref_set_updated_at
    BEFORE UPDATE ON public.employees_ref
    FOR EACH ROW EXECUTE FUNCTION public.tg_set_updated_at();

COMMENT ON TABLE public.employees_ref IS
    'Minimal employee reference data. No documents, no government IDs, no financial data.';
COMMENT ON COLUMN public.employees_ref.email_hash IS
    'HMAC-SHA256 blind index over the normalised email, keyed by an application pepper.';
