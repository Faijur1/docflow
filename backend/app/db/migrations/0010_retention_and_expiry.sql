-- =============================================================================
-- 0010 - Retention support and one additional lifecycle transition
-- =============================================================================
-- Two changes, both needed by the background sweeps.
--
-- 1. employees_ref.redacted_at
--
--    The DPDP Act gives the data principal a right to erasure (s.12). But
--    consents.employee_ref_id is ON DELETE RESTRICT and consents is append-only,
--    so an employee whose consent record exists CANNOT be deleted - and should
--    not be, because destroying the evidence that consent was given would
--    itself be a compliance failure.
--
--    The resolution is to delete when nothing references the employee, and to
--    redact when something does: overwrite the identifying fields, keep the row
--    so the consent record's foreign key and hash chain stay intact. s.8(7)
--    permits retention where compliance with law requires it. After redaction
--    the row is structurally valid but no longer identifies a person.
--
-- 2. transfers: allow consented -> expired
--
--    A transfer can sit in 'consented' until its consent lapses unused. The
--    0004 state machine had no edge for that, and 'cancelled' would be a false
--    record - nobody cancelled anything, the consent simply ran out. This adds
--    the one missing edge.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. Redaction bookkeeping
-- -----------------------------------------------------------------------------

ALTER TABLE public.employees_ref
    ADD COLUMN IF NOT EXISTS redacted_at timestamptz;

COMMENT ON COLUMN public.employees_ref.redacted_at IS
    'Set when identifying fields were overwritten to satisfy a right-to-erasure '
    'request while retaining referenced consent evidence. NULL means intact.';

-- Redacted rows are excluded from lookups, so the index that drives employee
-- matching should skip them.
DROP INDEX IF EXISTS public.employees_ref_email_hash_idx;
CREATE INDEX IF NOT EXISTS employees_ref_email_hash_idx
    ON public.employees_ref (email_hash) WHERE redacted_at IS NULL;

-- Drives the retention sweep.
CREATE INDEX IF NOT EXISTS employees_ref_purge_due_idx
    ON public.employees_ref (purge_after)
    WHERE purge_after IS NOT NULL AND redacted_at IS NULL;


-- A redacted row must actually be redacted. This makes a half-finished
-- redaction - one that left the real name or a working address behind - a
-- constraint violation rather than a silent privacy failure.
ALTER TABLE public.employees_ref
    DROP CONSTRAINT IF EXISTS employees_ref_redaction_is_complete;
ALTER TABLE public.employees_ref
    ADD CONSTRAINT employees_ref_redaction_is_complete
    CHECK (
        redacted_at IS NULL
        OR (
            full_name = '[erased]'
            AND email LIKE 'erased+%@erased.invalid'
            AND phone IS NULL
            AND phone_hash IS NULL
            AND employee_code IS NULL
        )
    );


-- -----------------------------------------------------------------------------
-- 2. The consented -> expired transition
-- -----------------------------------------------------------------------------
-- Replaces the function from 0004. The only change is the 'consented' row of
-- the transition table; everything else is carried over verbatim so the
-- machine's other guarantees are untouched.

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
        -- 'expired' added: consent granted, then lapsed before it was used.
        WHEN 'consented'       THEN ARRAY['in_progress','cancelled','failed','expired']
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


-- -----------------------------------------------------------------------------
-- 3. Sweep support indexes
-- -----------------------------------------------------------------------------

-- Tokens the expiry sweep must find.
CREATE INDEX IF NOT EXISTS consent_tokens_sweep_idx
    ON public.consent_tokens (expires_at)
    WHERE consumed_at IS NULL AND invalidated_at IS NULL;

-- Settled tokens the purge sweep may delete. They are staging state, never
-- evidence, so they can be removed once they are old enough to be useless for
-- debugging.
CREATE INDEX IF NOT EXISTS consent_tokens_settled_idx
    ON public.consent_tokens (created_at)
    WHERE consumed_at IS NOT NULL OR invalidated_at IS NOT NULL;

-- Transfers whose granted consent may have lapsed.
CREATE INDEX IF NOT EXISTS transfers_consented_idx
    ON public.transfers (consented_at) WHERE status = 'consented';
