-- =============================================================================
-- 0009 - transfer_documents
-- =============================================================================
-- WHAT THIS TABLE IS
--
-- A receipt per document that moved, and nothing more. It is the concrete form
-- of the platform's central promise: we record THAT a document was transferred,
-- never the document.
--
-- Each row holds a document type, a SHA-256 checksum, a byte size, and
-- timestamps. Both companies report independently, so if they later disagree
-- about what was sent, the two checksums settle it - and we resolved the
-- dispute while holding none of the content.
--
-- WHAT MUST NEVER BE ADDED TO THIS TABLE
--   * the document bytes, in any encoding
--   * a download URL, signed or otherwise, that resolves to the content
--   * extracted fields from inside a document (salary figures, PAN, dates)
-- Any of these would silently turn a metadata bridge into a document store,
-- along with every retention and breach obligation that follows.
-- =============================================================================

DO $$ BEGIN
    CREATE TYPE public.document_delivery_status AS ENUM (
        'pending',    -- in the agreed scope, not yet reported delivered
        'delivered',  -- sender reported it sent
        'confirmed',  -- receiver confirmed it arrived, checksums agree
        'mismatched', -- both reported, checksums DISAGREE - needs investigation
        'failed'      -- delivery attempted and failed
    );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS public.transfer_documents (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    transfer_id     uuid NOT NULL
                    REFERENCES public.transfers (id) ON DELETE CASCADE,
    document_type   public.document_type NOT NULL,

    status          public.document_delivery_status NOT NULL DEFAULT 'pending',

    -- --- Sender's report ----------------------------------------------------
    sender_checksum     text,
    sender_size_bytes   bigint,
    sent_at             timestamptz,

    -- --- Receiver's report --------------------------------------------------
    receiver_checksum   text,
    receiver_size_bytes bigint,
    received_at         timestamptz,

    -- Short, machine-readable reason when status is 'failed'.
    failure_code    text,

    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),

    -- --- Constraints -------------------------------------------------------
    CONSTRAINT transfer_documents_sender_checksum_format
        CHECK (sender_checksum IS NULL OR sender_checksum ~ '^[a-f0-9]{64}$'),
    CONSTRAINT transfer_documents_receiver_checksum_format
        CHECK (receiver_checksum IS NULL OR receiver_checksum ~ '^[a-f0-9]{64}$'),
    -- A document larger than 100 MB is not an employment record; it is either
    -- a mistake or an attempt to use us as a pipe for something else.
    CONSTRAINT transfer_documents_sender_size_sane
        CHECK (sender_size_bytes IS NULL
               OR (sender_size_bytes > 0 AND sender_size_bytes <= 104857600)),
    CONSTRAINT transfer_documents_receiver_size_sane
        CHECK (receiver_size_bytes IS NULL
               OR (receiver_size_bytes > 0 AND receiver_size_bytes <= 104857600)),
    CONSTRAINT transfer_documents_failure_code_len
        CHECK (failure_code IS NULL OR char_length(failure_code) <= 64),
    CONSTRAINT transfer_documents_failure_consistency
        CHECK (status = 'failed' OR failure_code IS NULL),
    -- 'delivered' means the sender has actually reported; the columns must back
    -- the status up rather than merely claim it.
    CONSTRAINT transfer_documents_delivered_has_report
        CHECK (status NOT IN ('delivered', 'confirmed', 'mismatched')
               OR (sender_checksum IS NOT NULL AND sent_at IS NOT NULL)),
    CONSTRAINT transfer_documents_confirmed_has_both
        CHECK (status NOT IN ('confirmed', 'mismatched')
               OR (receiver_checksum IS NOT NULL AND received_at IS NOT NULL))
);

-- One row per document type per transfer.
CREATE UNIQUE INDEX IF NOT EXISTS transfer_documents_unique_type
    ON public.transfer_documents (transfer_id, document_type);

CREATE INDEX IF NOT EXISTS transfer_documents_transfer_idx
    ON public.transfer_documents (transfer_id);
-- Operational alert query: checksums that disagree need a human.
CREATE INDEX IF NOT EXISTS transfer_documents_mismatch_idx
    ON public.transfer_documents (transfer_id) WHERE status = 'mismatched';

DROP TRIGGER IF EXISTS transfer_documents_set_updated_at ON public.transfer_documents;
CREATE TRIGGER transfer_documents_set_updated_at
    BEFORE UPDATE ON public.transfer_documents
    FOR EACH ROW EXECUTE FUNCTION public.tg_set_updated_at();


-- -----------------------------------------------------------------------------
-- Checksum agreement is decided by the database, not by either party
-- -----------------------------------------------------------------------------
-- Neither company gets to declare a match. When both reports are present the
-- database compares them and sets the status itself, so a company cannot mark
-- its own delivery 'confirmed' while sending something different.

CREATE OR REPLACE FUNCTION public.tg_transfer_documents_reconcile()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $fn$
BEGIN
    IF NEW.sender_checksum IS NOT NULL AND NEW.receiver_checksum IS NOT NULL THEN
        IF NEW.sender_checksum = NEW.receiver_checksum
           AND NEW.sender_size_bytes IS NOT DISTINCT FROM NEW.receiver_size_bytes THEN
            NEW.status := 'confirmed';
        ELSE
            NEW.status := 'mismatched';
        END IF;
    ELSIF NEW.sender_checksum IS NOT NULL AND NEW.status = 'pending' THEN
        NEW.status := 'delivered';
    END IF;
    RETURN NEW;
END;
$fn$;

DROP TRIGGER IF EXISTS transfer_documents_reconcile ON public.transfer_documents;
CREATE TRIGGER transfer_documents_reconcile
    BEFORE INSERT OR UPDATE ON public.transfer_documents
    FOR EACH ROW EXECUTE FUNCTION public.tg_transfer_documents_reconcile();


-- -----------------------------------------------------------------------------
-- A report, once given, is final
-- -----------------------------------------------------------------------------
-- Letting a party rewrite its own checksum after the fact would destroy the
-- evidentiary value of the pair.

CREATE OR REPLACE FUNCTION public.tg_transfer_documents_guard()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $fn$
BEGIN
    IF OLD.sender_checksum IS NOT NULL
       AND NEW.sender_checksum IS DISTINCT FROM OLD.sender_checksum THEN
        RAISE EXCEPTION
            'Sender report for document % is already recorded and is final', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;

    IF OLD.receiver_checksum IS NOT NULL
       AND NEW.receiver_checksum IS DISTINCT FROM OLD.receiver_checksum THEN
        RAISE EXCEPTION
            'Receiver report for document % is already recorded and is final', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;

    IF NEW.transfer_id IS DISTINCT FROM OLD.transfer_id
    OR NEW.document_type IS DISTINCT FROM OLD.document_type THEN
        RAISE EXCEPTION 'Document receipt % cannot be re-pointed', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;

    RETURN NEW;
END;
$fn$;

DROP TRIGGER IF EXISTS transfer_documents_guard ON public.transfer_documents;
CREATE TRIGGER transfer_documents_guard
    BEFORE UPDATE ON public.transfer_documents
    FOR EACH ROW EXECUTE FUNCTION public.tg_transfer_documents_guard();


-- -----------------------------------------------------------------------------
-- Same lockdown posture as every other table (see 0007)
-- -----------------------------------------------------------------------------
ALTER TABLE public.transfer_documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.transfer_documents FORCE  ROW LEVEL SECURITY;
-- No policies: deny by default.

REVOKE ALL ON public.transfer_documents FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON public.transfer_documents TO service_role;
-- Deliberately no DELETE: a receipt is a record of something that happened.

COMMENT ON TABLE public.transfer_documents IS
    'Per-document receipts: type, checksum, size, timestamps. Never content.';
COMMENT ON COLUMN public.transfer_documents.sender_checksum IS
    'SHA-256 of the document as sent. The document itself is never stored here.';
