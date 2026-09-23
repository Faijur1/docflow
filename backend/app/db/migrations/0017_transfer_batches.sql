-- =============================================================================
-- 0017 - transfer_batches and transfer_batch_rows
-- =============================================================================
-- WHAT THESE TABLES ARE
--
-- Bookkeeping for one uploaded manifest: how many rows it had, which became
-- transfers, and which did not and why. They exist so that a batch interrupted
-- half way can be resumed rather than repeated, and so an operator can see what
-- failed without opening fifty transfers.
--
-- WHAT MUST NEVER BE ADDED TO THESE TABLES
--   * the employee's name, email, phone, or employment dates
--   * the uploaded CSV, in any form
--   * the destination company for a row, beyond what the created transfer holds
--
-- A manifest of people leaving one employer for another is more concentrated
-- personal data than any single transfer: it discloses who is departing, when,
-- and to whom, for many people at once. The platform already stores what it
-- needs in employees_ref and transfers, both of which have their own retention
-- and erasure paths. A second copy here would have neither.
--
-- So a row records a ROW NUMBER and an OUTCOME. The operator holds the file
-- they uploaded and matches failures against it by line. That is enough to act
-- on, and it means an accidental disclosure of this table discloses arithmetic
-- rather than people.
-- =============================================================================


DO $$ BEGIN
    CREATE TYPE public.batch_status AS ENUM (
        'pending',           -- persisted, not yet started
        'processing',        -- rows are being created
        'completed',         -- every row that was going to be created, was
        'partially_failed',  -- some rows created, some refused
        'failed'             -- nothing was created
    );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    CREATE TYPE public.batch_row_status AS ENUM (
        'pending',
        'created',
        'failed'
    );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;


-- -----------------------------------------------------------------------------
-- transfer_batches
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS public.transfer_batches (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    -- The RECEIVING company, which is the only party that can create transfers
    -- and therefore the only one that can upload a manifest. RESTRICT for the
    -- same reason as everywhere else (see 0016): this is a record of something
    -- that happened, and it outlives tidiness.
    company_id      uuid NOT NULL
                    REFERENCES public.companies (id) ON DELETE RESTRICT,

    status          public.batch_status NOT NULL DEFAULT 'pending',

    -- Declared when the batch is persisted; the others are reconciled as rows
    -- complete, so a resumed batch can be checked against its own arithmetic.
    row_count       integer NOT NULL,
    created_count   integer NOT NULL DEFAULT 0,
    failed_count    integer NOT NULL DEFAULT 0,

    -- SHA-256 of the uploaded bytes. The ONLY thing retained from the file:
    -- re-uploading the same manifest returns the same batch instead of creating
    -- a second set of transfers and a second round of consent emails.
    --
    -- A hash is not reversible into the manifest, but it does confirm a guess:
    -- anyone who already has an identical file can tell it was uploaded. That
    -- is an acceptable trade for idempotency on a table holding nothing else.
    content_hash    text NOT NULL,

    -- Which user uploaded it. No foreign key, matching audit_log.actor_id: the
    -- record should survive the account.
    created_by      uuid,

    created_at      timestamptz NOT NULL DEFAULT now(),
    started_at      timestamptz,
    finished_at     timestamptz,
    updated_at      timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT transfer_batches_content_hash_format
        CHECK (content_hash ~ '^[a-f0-9]{64}$'),
    -- The cap lives in the application too, where it can say something useful.
    -- Here it is a backstop: a batch row count outside this range means
    -- something bypassed the parser.
    CONSTRAINT transfer_batches_row_count_sane
        CHECK (row_count > 0 AND row_count <= 1000),
    CONSTRAINT transfer_batches_counts_non_negative
        CHECK (created_count >= 0 AND failed_count >= 0),
    -- Outcomes cannot exceed the work. Catches a double-counted resume, which
    -- is the specific way a resumable job goes wrong.
    CONSTRAINT transfer_batches_counts_within_row_count
        CHECK (created_count + failed_count <= row_count),
    -- A finished batch must have actually started.
    CONSTRAINT transfer_batches_finished_after_started
        CHECK (finished_at IS NULL
               OR (started_at IS NOT NULL AND finished_at >= started_at)),
    CONSTRAINT transfer_batches_terminal_is_finished
        CHECK (status IN ('pending', 'processing') OR finished_at IS NOT NULL),
    -- 'completed' means nothing was refused; 'failed' means nothing was made.
    -- Stating these as constraints stops a status that contradicts its counts.
    CONSTRAINT transfer_batches_completed_has_no_failures
        CHECK (status <> 'completed' OR failed_count = 0),
    CONSTRAINT transfer_batches_failed_created_nothing
        CHECK (status <> 'failed' OR created_count = 0),
    CONSTRAINT transfer_batches_partial_has_both
        CHECK (status <> 'partially_failed'
               OR (created_count > 0 AND failed_count > 0))
);

-- One batch per identical upload per company. The partial index excludes
-- failed batches so that fixing a manifest and re-uploading it is possible;
-- re-uploading one that succeeded is not.
CREATE UNIQUE INDEX IF NOT EXISTS transfer_batches_idempotent
    ON public.transfer_batches (company_id, content_hash)
    WHERE status <> 'failed';

CREATE INDEX IF NOT EXISTS transfer_batches_company_time_idx
    ON public.transfer_batches (company_id, created_at DESC);

-- The recovery query: batches left mid-flight by an instance that went away.
CREATE INDEX IF NOT EXISTS transfer_batches_unfinished_idx
    ON public.transfer_batches (status, started_at)
    WHERE status IN ('pending', 'processing');

DROP TRIGGER IF EXISTS transfer_batches_set_updated_at ON public.transfer_batches;
CREATE TRIGGER transfer_batches_set_updated_at
    BEFORE UPDATE ON public.transfer_batches
    FOR EACH ROW EXECUTE FUNCTION public.tg_set_updated_at();


-- -----------------------------------------------------------------------------
-- transfer_batch_rows
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS public.transfer_batch_rows (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    batch_id        uuid NOT NULL
                    REFERENCES public.transfer_batches (id) ON DELETE CASCADE,

    -- The line in the operator's own file, 1-based over data rows. This is the
    -- ONLY handle back to a person, and it is one only the operator can resolve
    -- because only they hold the file.
    row_number      integer NOT NULL,

    status          public.batch_row_status NOT NULL DEFAULT 'pending',

    -- Set when the row becomes a transfer. RESTRICT rather than CASCADE: if a
    -- transfer is ever removed, losing the record that a manifest created it
    -- would be losing the more interesting half.
    transfer_id     uuid
                    REFERENCES public.transfers (id) ON DELETE RESTRICT,

    -- Machine-readable reason, e.g. 'company_not_eligible', 'invalid_email'.
    error_code      text,
    -- Human-readable, and deliberately bounded. Must never echo the row: a
    -- validation message quoting the value that failed would put the employee's
    -- address straight back into this table.
    error_detail    text,

    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT transfer_batch_rows_row_number_positive
        CHECK (row_number > 0),
    CONSTRAINT transfer_batch_rows_error_code_len
        CHECK (error_code IS NULL OR char_length(error_code) <= 64),
    CONSTRAINT transfer_batch_rows_error_detail_len
        CHECK (error_detail IS NULL OR char_length(error_detail) <= 500),
    -- The status and the columns must agree, rather than the status merely
    -- claiming something.
    CONSTRAINT transfer_batch_rows_created_has_transfer
        CHECK (status <> 'created' OR transfer_id IS NOT NULL),
    CONSTRAINT transfer_batch_rows_failed_has_reason
        CHECK (status <> 'failed' OR error_code IS NOT NULL),
    -- A row that failed did not also create a transfer. This is the invariant
    -- a broken resume would violate first.
    CONSTRAINT transfer_batch_rows_failed_created_nothing
        CHECK (status <> 'failed' OR transfer_id IS NULL)
);

-- One row per line per batch. Also what makes a resume safe: re-processing a
-- line cannot insert a second record of it.
CREATE UNIQUE INDEX IF NOT EXISTS transfer_batch_rows_unique_line
    ON public.transfer_batch_rows (batch_id, row_number);

-- The resume query: what is left to do in this batch.
CREATE INDEX IF NOT EXISTS transfer_batch_rows_pending_idx
    ON public.transfer_batch_rows (batch_id)
    WHERE status = 'pending';

-- One transfer is created by at most one manifest line.
CREATE UNIQUE INDEX IF NOT EXISTS transfer_batch_rows_unique_transfer
    ON public.transfer_batch_rows (transfer_id)
    WHERE transfer_id IS NOT NULL;

DROP TRIGGER IF EXISTS transfer_batch_rows_set_updated_at ON public.transfer_batch_rows;
CREATE TRIGGER transfer_batch_rows_set_updated_at
    BEFORE UPDATE ON public.transfer_batch_rows
    FOR EACH ROW EXECUTE FUNCTION public.tg_set_updated_at();


-- -----------------------------------------------------------------------------
-- Same lockdown posture as every other table (see 0007)
-- -----------------------------------------------------------------------------
ALTER TABLE public.transfer_batches     ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.transfer_batches     FORCE  ROW LEVEL SECURITY;
ALTER TABLE public.transfer_batch_rows  ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.transfer_batch_rows  FORCE  ROW LEVEL SECURITY;
-- No policies: deny by default.

REVOKE ALL ON public.transfer_batches    FROM PUBLIC, anon, authenticated;
REVOKE ALL ON public.transfer_batch_rows FROM PUBLIC, anon, authenticated;

GRANT SELECT, INSERT, UPDATE ON public.transfer_batches    TO service_role;
GRANT SELECT, INSERT, UPDATE ON public.transfer_batch_rows TO service_role;

-- And then take back what Supabase granted before we got here.
--
-- A bare GRANT of three privileges does NOT restrict the role to three: in this
-- project service_role already holds ALL on every table in this schema, through
-- default privileges applied at creation. Every per-table GRANT in these
-- migrations has therefore been additive, and any comment claiming "no DELETE"
-- described an intention rather than a state. Checked against transfers,
-- consents, transfer_documents and audit_log - all four show DELETE and
-- TRUNCATE for service_role today.
--
-- So the revoke is the line that does the work. The application never deletes
-- a batch or a row, and when a retention sweep eventually needs to, granting it
-- back should be a deliberate edit rather than a capability that was quietly
-- there all along.
REVOKE DELETE, TRUNCATE ON public.transfer_batches    FROM service_role;
REVOKE DELETE, TRUNCATE ON public.transfer_batch_rows FROM service_role;


COMMENT ON TABLE public.transfer_batches IS
    'One uploaded manifest: counts and status. Never the file, never the people.';
COMMENT ON COLUMN public.transfer_batches.content_hash IS
    'SHA-256 of the uploaded bytes, kept only so a re-upload is idempotent. The '
    'manifest itself is never stored.';
COMMENT ON TABLE public.transfer_batch_rows IS
    'Per-line outcome of a manifest. Holds a row number and a result - never '
    'the employee. The operator resolves a row number against their own file.';
COMMENT ON COLUMN public.transfer_batch_rows.error_detail IS
    'Reason only. Must never quote the offending value: that would put the '
    'employee''s data back into a table designed not to hold it.';
