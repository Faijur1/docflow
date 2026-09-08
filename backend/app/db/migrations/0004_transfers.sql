-- =============================================================================
-- 0004 - transfers
-- =============================================================================
-- A transfer is one request to move a defined set of document types from a
-- former employer to a new employer, for one employee.
--
-- Lifecycle (enforced by trigger, not merely documented):
--
--   requested --> consent_pending --> consented --> in_progress --> completed
--       |               |                 |              |
--       |               +--> expired      |              +--> failed
--       +--> cancelled  +--> cancelled    +--> cancelled
--                       +--> failed       +--> failed
--
-- completed / failed / cancelled / expired are terminal.
-- =============================================================================

CREATE TABLE IF NOT EXISTS public.transfers (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    -- Former employer: holds the documents and will release them.
    from_company_id     uuid NOT NULL
                        REFERENCES public.companies (id) ON DELETE RESTRICT,
    -- New employer: raised the request and will receive the documents.
    to_company_id       uuid NOT NULL
                        REFERENCES public.companies (id) ON DELETE RESTRICT,
    employee_ref_id     uuid NOT NULL
                        REFERENCES public.employees_ref (id) ON DELETE RESTRICT,

    -- Exactly which document types were asked for. The consent record must
    -- cover this set; anything outside it is refused at execution time.
    requested_documents public.document_type[] NOT NULL,

    status              public.transfer_status NOT NULL DEFAULT 'requested',

    -- --- Lifecycle timestamps (set as the transfer advances) ----------------
    requested_at         timestamptz NOT NULL DEFAULT now(),
    consent_requested_at timestamptz,
    consented_at         timestamptz,
    started_at           timestamptz,
    completed_at         timestamptz,

    -- Consent invitations must not live forever.
    consent_expires_at  timestamptz,

    -- Populated on 'failed'. A short machine-readable code plus safe detail -
    -- never a raw provider error, which could leak internals.
    failure_code        text,
    failure_detail      text,

    -- Who raised the request, for accountability.
    initiated_by_type   public.actor_type NOT NULL DEFAULT 'company_user',
    initiated_by_id     uuid,

    -- Caller-supplied key making retries safe: replaying a request with the
    -- same key must not create a second transfer.
    idempotency_key     text,

    -- Non-sensitive integration metadata only (connector name, correlation ids).
    -- Never document content. Enforced as an object, not an array or scalar.
    metadata            jsonb NOT NULL DEFAULT '{}'::jsonb,

    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),

    -- --- Constraints -------------------------------------------------------
    -- A company cannot transfer to itself.
    CONSTRAINT transfers_distinct_companies
        CHECK (from_company_id <> to_company_id),
    -- At least one document type, bounded above to stop absurd payloads.
    CONSTRAINT transfers_documents_non_empty
        CHECK (array_length(requested_documents, 1) BETWEEN 1 AND 20),
    CONSTRAINT transfers_documents_no_nulls
        CHECK (array_position(requested_documents, NULL) IS NULL),
    CONSTRAINT transfers_metadata_is_object
        CHECK (jsonb_typeof(metadata) = 'object'),
    -- Terminal success must be timestamped; anything else must not be.
    CONSTRAINT transfers_completed_consistency
        CHECK ((status = 'completed') = (completed_at IS NOT NULL)),
    -- Failure detail belongs only on failures.
    CONSTRAINT transfers_failure_consistency
        CHECK (status = 'failed' OR (failure_code IS NULL AND failure_detail IS NULL)),
    CONSTRAINT transfers_failure_code_len
        CHECK (failure_code IS NULL OR char_length(failure_code) <= 64),
    CONSTRAINT transfers_failure_detail_len
        CHECK (failure_detail IS NULL OR char_length(failure_detail) <= 1000),
    CONSTRAINT transfers_idempotency_key_len
        CHECK (idempotency_key IS NULL
               OR char_length(idempotency_key) BETWEEN 8 AND 128),
    -- Timestamps must not run backwards.
    CONSTRAINT transfers_timeline_order
        CHECK (
            (consented_at IS NULL OR consent_requested_at IS NULL
                OR consented_at >= consent_requested_at)
            AND (started_at IS NULL OR consented_at IS NULL
                OR started_at >= consented_at)
            AND (completed_at IS NULL OR started_at IS NULL
                OR completed_at >= started_at)
        )
);

-- Idempotency is scoped to the requesting company so one tenant cannot probe or
-- collide with another tenant's keys.
CREATE UNIQUE INDEX IF NOT EXISTS transfers_idempotency_key_uniq
    ON public.transfers (to_company_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

-- Dashboard queries: a company's transfers, newest first, in both directions.
CREATE INDEX IF NOT EXISTS transfers_from_company_idx
    ON public.transfers (from_company_id, created_at DESC);
CREATE INDEX IF NOT EXISTS transfers_to_company_idx
    ON public.transfers (to_company_id, created_at DESC);
CREATE INDEX IF NOT EXISTS transfers_employee_idx
    ON public.transfers (employee_ref_id, created_at DESC);
CREATE INDEX IF NOT EXISTS transfers_status_idx
    ON public.transfers (status);
-- Drives the background sweep that expires unanswered consent invitations.
CREATE INDEX IF NOT EXISTS transfers_consent_expiry_idx
    ON public.transfers (consent_expires_at)
    WHERE status = 'consent_pending';

DROP TRIGGER IF EXISTS transfers_set_updated_at ON public.transfers;
CREATE TRIGGER transfers_set_updated_at
    BEFORE UPDATE ON public.transfers
    FOR EACH ROW EXECUTE FUNCTION public.tg_set_updated_at();


-- -----------------------------------------------------------------------------
-- Status lifecycle enforcement
-- -----------------------------------------------------------------------------
-- Application bugs, race conditions, and manual console edits can all push a
-- row into a nonsensical state. Encoding the state machine in the database
-- makes an illegal transition impossible regardless of how the write arrives.

CREATE OR REPLACE FUNCTION public.tg_transfers_guard_status()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $fn$
DECLARE
    allowed public.transfer_status[];
BEGIN
    IF NEW.status = OLD.status THEN
        RETURN NEW;
    END IF;

    allowed := CASE OLD.status
        WHEN 'requested'       THEN ARRAY['consent_pending','cancelled','failed']
        WHEN 'consent_pending' THEN ARRAY['consented','expired','cancelled','failed']
        WHEN 'consented'       THEN ARRAY['in_progress','cancelled','failed']
        WHEN 'in_progress'     THEN ARRAY['completed','failed']
        -- Terminal states accept nothing.
        ELSE ARRAY[]::text[]
    END::public.transfer_status[];

    IF NOT (NEW.status = ANY (allowed)) THEN
        RAISE EXCEPTION
            'Illegal transfer status transition: % -> % (transfer %)',
            OLD.status, NEW.status, OLD.id
            USING ERRCODE = 'check_violation';
    END IF;

    -- Stamp the timeline automatically so it can never disagree with status.
    IF NEW.status = 'consent_pending' AND NEW.consent_requested_at IS NULL THEN
        NEW.consent_requested_at := now();
    ELSIF NEW.status = 'consented' AND NEW.consented_at IS NULL THEN
        NEW.consented_at := now();
    ELSIF NEW.status = 'in_progress' AND NEW.started_at IS NULL THEN
        NEW.started_at := now();
    ELSIF NEW.status = 'completed' AND NEW.completed_at IS NULL THEN
        NEW.completed_at := now();
    END IF;

    RETURN NEW;
END;
$fn$;

DROP TRIGGER IF EXISTS transfers_guard_status ON public.transfers;
CREATE TRIGGER transfers_guard_status
    BEFORE UPDATE OF status ON public.transfers
    FOR EACH ROW EXECUTE FUNCTION public.tg_transfers_guard_status();


-- Immutability of the core relationships: who and what a transfer is about must
-- never change after creation, or the audit trail becomes meaningless.
CREATE OR REPLACE FUNCTION public.tg_transfers_guard_immutable()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $fn$
BEGIN
    IF NEW.from_company_id     IS DISTINCT FROM OLD.from_company_id
    OR NEW.to_company_id       IS DISTINCT FROM OLD.to_company_id
    OR NEW.employee_ref_id     IS DISTINCT FROM OLD.employee_ref_id
    OR NEW.requested_documents IS DISTINCT FROM OLD.requested_documents
    OR NEW.requested_at        IS DISTINCT FROM OLD.requested_at THEN
        RAISE EXCEPTION
            'Transfer % has immutable parties and document scope; create a new transfer instead',
            OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$fn$;

DROP TRIGGER IF EXISTS transfers_guard_immutable ON public.transfers;
CREATE TRIGGER transfers_guard_immutable
    BEFORE UPDATE ON public.transfers
    FOR EACH ROW EXECUTE FUNCTION public.tg_transfers_guard_immutable();

COMMENT ON TABLE public.transfers IS
    'Transfer requests and their lifecycle. Metadata only - no document content.';
