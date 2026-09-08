-- =============================================================================
-- 0001 - Extensions, enum types, and shared helper functions
-- =============================================================================
-- Run migrations in filename order. Each file is idempotent where practical so
-- a partially applied migration can be re-run safely.
-- =============================================================================

-- gen_random_uuid() is built into PostgreSQL 13+. sha256() is built in since
-- PostgreSQL 11. We deliberately avoid depending on pgcrypto so the hash chain
-- keeps working even if extension availability changes.

-- -----------------------------------------------------------------------------
-- Enum types
-- -----------------------------------------------------------------------------
-- Enums (rather than free-text + CHECK) make invalid states unrepresentable and
-- give us a compile-time-ish guarantee on the application side.

DO $$ BEGIN
    CREATE TYPE public.company_status AS ENUM (
        'pending_verification',  -- registered, not yet vetted
        'verified',              -- may initiate and receive transfers
        'suspended',             -- temporarily blocked (e.g. abuse investigation)
        'deactivated'            -- permanently offboarded
    );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    CREATE TYPE public.transfer_status AS ENUM (
        'requested',        -- new employer raised the request
        'consent_pending',  -- employee has been asked to approve
        'consented',        -- employee approved; ready to execute
        'in_progress',      -- documents are being pulled/pushed
        'completed',        -- terminal: success
        'failed',           -- terminal: execution error
        'cancelled',        -- terminal: withdrawn by a party before completion
        'expired'           -- terminal: employee never responded in time
    );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    CREATE TYPE public.document_type AS ENUM (
        'experience_letter',
        'relieving_letter',
        'salary_slip',
        'form_16',
        'pf_uan_details',
        'offer_letter'
    );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    -- How we proved the human granting consent is the employee.
    CREATE TYPE public.consent_verification_method AS ENUM (
        'email_otp',
        'sms_otp',
        'aadhaar_esign',    -- reserved for a future digital-signature integration
        'digilocker'        -- reserved
    );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    -- 'grant' creates consent; 'withdrawal' revokes an earlier grant. Both are
    -- inserts - the consents table is never updated.
    CREATE TYPE public.consent_kind AS ENUM ('grant', 'withdrawal');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    CREATE TYPE public.actor_type AS ENUM (
        'company_user',  -- a person acting for an employer
        'employee',      -- the data principal
        'system',        -- scheduled jobs, expiry sweeps
        'api_client'     -- machine-to-machine integration
    );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

-- -----------------------------------------------------------------------------
-- Helper: keep updated_at honest
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.tg_set_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
-- Empty search_path prevents search-path hijacking in a SECURITY DEFINER-style
-- context; we fully qualify everything we touch.
SET search_path = ''
AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

-- -----------------------------------------------------------------------------
-- Helper: reject any UPDATE or DELETE (append-only enforcement)
-- -----------------------------------------------------------------------------
-- Used by consents and audit_log. This blocks even the service role and the
-- table owner, because it runs inside the write path rather than relying on
-- privileges. Only a superuser disabling the trigger can bypass it, which is
-- itself an auditable event at the database level.
CREATE OR REPLACE FUNCTION public.tg_reject_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    RAISE EXCEPTION
        'Table %.% is append-only; % is not permitted (attempted on row id %)',
        TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_OP,
        COALESCE(OLD.id::text, '<unknown>')
        USING ERRCODE = 'restrict_violation';
END;
$$;

-- -----------------------------------------------------------------------------
-- Helper: canonical SHA-256 hex digest of a text payload
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.sha256_hex(payload text)
RETURNS text
LANGUAGE sql
IMMUTABLE
SET search_path = ''
AS $$
    SELECT encode(sha256(convert_to(payload, 'UTF8')), 'hex');
$$;

COMMENT ON FUNCTION public.sha256_hex(text) IS
    'Hex SHA-256 of a UTF-8 text payload. Used to build tamper-evident hash chains.';
