-- =============================================================================
-- 0006 - audit_log  (APPEND-ONLY, HASH-CHAINED)
-- =============================================================================
-- Every consequential action is recorded here: who did what, to which entity,
-- when, and from where. Like consents, the table is append-only and chained, so
-- an attacker who gains write access cannot quietly erase their tracks.
--
-- What must NEVER be written into this table:
--   * document content or download URLs
--   * OTPs, API keys, tokens, passwords, or their fragments
--   * full contact details (reference the employee by id instead)
-- The metadata column is for identifiers and outcomes, not payloads.
-- =============================================================================

CREATE TABLE IF NOT EXISTS public.audit_log (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq             bigint GENERATED ALWAYS AS IDENTITY,

    -- --- Who ----------------------------------------------------------------
    actor_type      public.actor_type NOT NULL,
    -- The acting user / employee / api key id. NULL for 'system'.
    actor_id        uuid,
    -- Tenant the action belongs to, for scoped audit queries. NULL only for
    -- platform-level events such as company registration.
    company_id      uuid REFERENCES public.companies (id) ON DELETE SET NULL,

    -- --- What ---------------------------------------------------------------
    -- Dotted verb, e.g. 'transfer.created', 'consent.granted', 'api_key.revoked'.
    action          text NOT NULL,
    entity_type     text NOT NULL,
    entity_id       uuid,
    -- Denormalised for the common "show me this transfer's history" query.
    transfer_id     uuid REFERENCES public.transfers (id) ON DELETE SET NULL,

    -- Outcome of the action, so failed and denied attempts are auditable too.
    outcome         text NOT NULL DEFAULT 'success',

    -- --- Context ------------------------------------------------------------
    ip_address      inet,
    user_agent      text,
    -- Correlates a log entry with the API request that produced it.
    request_id      uuid,

    -- Structured, non-sensitive detail. Object-only by constraint.
    metadata        jsonb NOT NULL DEFAULT '{}'::jsonb,

    occurred_at     timestamptz NOT NULL DEFAULT now(),

    -- --- Tamper-evident chain ----------------------------------------------
    prev_hash       text NOT NULL,
    record_hash     text NOT NULL,

    CONSTRAINT audit_log_action_format
        CHECK (action ~ '^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$'),
    CONSTRAINT audit_log_entity_type_format
        CHECK (entity_type ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT audit_log_outcome_allowed
        CHECK (outcome IN ('success', 'failure', 'denied')),
    CONSTRAINT audit_log_user_agent_len
        CHECK (user_agent IS NULL OR char_length(user_agent) <= 512),
    CONSTRAINT audit_log_metadata_is_object
        CHECK (jsonb_typeof(metadata) = 'object'),
    -- Bound the metadata so the log cannot be used as a document store.
    CONSTRAINT audit_log_metadata_size
        CHECK (pg_column_size(metadata) <= 8192),
    -- A non-system actor must be identified.
    CONSTRAINT audit_log_actor_identified
        CHECK (actor_type = 'system' OR actor_id IS NOT NULL),
    CONSTRAINT audit_log_prev_hash_format
        CHECK (prev_hash ~ '^[a-f0-9]{64}$'),
    CONSTRAINT audit_log_record_hash_format
        CHECK (record_hash ~ '^[a-f0-9]{64}$')
);

CREATE UNIQUE INDEX IF NOT EXISTS audit_log_seq_key
    ON public.audit_log (seq);

-- Tenant-scoped audit browsing, newest first.
CREATE INDEX IF NOT EXISTS audit_log_company_time_idx
    ON public.audit_log (company_id, occurred_at DESC);
-- Full history of one transfer.
CREATE INDEX IF NOT EXISTS audit_log_transfer_idx
    ON public.audit_log (transfer_id, occurred_at DESC)
    WHERE transfer_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS audit_log_actor_idx
    ON public.audit_log (actor_id, occurred_at DESC)
    WHERE actor_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS audit_log_action_time_idx
    ON public.audit_log (action, occurred_at DESC);
CREATE INDEX IF NOT EXISTS audit_log_entity_idx
    ON public.audit_log (entity_type, entity_id);
CREATE INDEX IF NOT EXISTS audit_log_request_idx
    ON public.audit_log (request_id) WHERE request_id IS NOT NULL;
-- Security review: every denied or failed attempt, cheaply.
CREATE INDEX IF NOT EXISTS audit_log_failures_idx
    ON public.audit_log (occurred_at DESC) WHERE outcome <> 'success';


-- -----------------------------------------------------------------------------
-- Canonical serialisation and chain sealing
-- -----------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.audit_canonical_payload(row_in public.audit_log)
RETURNS text
LANGUAGE sql
IMMUTABLE
SET search_path = ''
AS $fn$
    SELECT concat_ws('|',
        row_in.id::text,
        row_in.actor_type::text,
        COALESCE(row_in.actor_id::text, ''),
        COALESCE(row_in.company_id::text, ''),
        row_in.action,
        row_in.entity_type,
        COALESCE(row_in.entity_id::text, ''),
        COALESCE(row_in.transfer_id::text, ''),
        row_in.outcome,
        COALESCE(host(row_in.ip_address), ''),
        COALESCE(row_in.user_agent, ''),
        COALESCE(row_in.request_id::text, ''),
        -- jsonb sorts keys canonically, so this text form is stable.
        row_in.metadata::text,
        to_char(row_in.occurred_at AT TIME ZONE 'UTC',
                'YYYY-MM-DD"T"HH24:MI:SS.USOF')
    );
$fn$;

CREATE OR REPLACE FUNCTION public.tg_audit_log_seal()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $fn$
DECLARE
    last_hash text;
BEGIN
    -- Serialise appends so concurrent writers cannot fork the chain.
    PERFORM pg_advisory_xact_lock(hashtext('public.audit_log.chain'));

    SELECT a.record_hash INTO last_hash
    FROM public.audit_log a
    ORDER BY a.seq DESC
    LIMIT 1;

    NEW.prev_hash := COALESCE(last_hash, repeat('0', 64));
    NEW.record_hash := public.sha256_hex(
        NEW.prev_hash || '|' || public.audit_canonical_payload(NEW)
    );

    RETURN NEW;
END;
$fn$;

DROP TRIGGER IF EXISTS audit_log_seal ON public.audit_log;
CREATE TRIGGER audit_log_seal
    BEFORE INSERT ON public.audit_log
    FOR EACH ROW EXECUTE FUNCTION public.tg_audit_log_seal();

DROP TRIGGER IF EXISTS audit_log_no_mutation ON public.audit_log;
CREATE TRIGGER audit_log_no_mutation
    BEFORE UPDATE OR DELETE ON public.audit_log
    FOR EACH ROW EXECUTE FUNCTION public.tg_reject_mutation();


CREATE OR REPLACE FUNCTION public.verify_audit_chain()
RETURNS TABLE (seq bigint, audit_id uuid, problem text)
LANGUAGE plpgsql
STABLE
SET search_path = ''
AS $fn$
DECLARE
    r          public.audit_log%ROWTYPE;
    expected   text := repeat('0', 64);
    recomputed text;
BEGIN
    FOR r IN SELECT * FROM public.audit_log ORDER BY public.audit_log.seq ASC LOOP
        IF r.prev_hash <> expected THEN
            seq := r.seq; audit_id := r.id;
            problem := format('prev_hash mismatch: expected %s, found %s',
                              expected, r.prev_hash);
            RETURN NEXT;
        END IF;

        recomputed := public.sha256_hex(
            r.prev_hash || '|' || public.audit_canonical_payload(r)
        );
        IF recomputed <> r.record_hash THEN
            seq := r.seq; audit_id := r.id;
            problem := 'record_hash mismatch: row content was altered';
            RETURN NEXT;
        END IF;

        expected := r.record_hash;
    END LOOP;
END;
$fn$;

COMMENT ON TABLE public.audit_log IS
    'Append-only, hash-chained record of every consequential action.';
COMMENT ON COLUMN public.audit_log.metadata IS
    'Non-sensitive structured detail only. Never secrets or document content.';
