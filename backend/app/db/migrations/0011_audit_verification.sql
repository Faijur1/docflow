-- =============================================================================
-- 0011 - Single-record chain verification
-- =============================================================================
-- verify_consent_chain() and verify_audit_chain() (migrations 0005 and 0006)
-- walk the ENTIRE chain. That is what an auditor or regulator needs, but it is
-- the wrong tool for a company asking a narrower question:
--
--     "Is MY consent record still exactly what was recorded?"
--
-- Answering that with the full-chain function would mean exposing global
-- sequence numbers and row counts across every tenant. These functions answer
-- it for one row, revealing nothing about any other.
--
-- Note what a single-record check can and cannot prove. It confirms the row's
-- own content still hashes to its stored record_hash - so the row has not been
-- edited. It does NOT prove the row's position in the chain is unbroken; only
-- the full walk does that. The response wording must not overstate it.
-- =============================================================================

CREATE OR REPLACE FUNCTION public.verify_consent_record(p_consent_id uuid)
RETURNS TABLE (
    consent_id      uuid,
    seq             bigint,
    content_intact  boolean,
    links_to_prev   boolean,
    stored_hash     text,
    computed_hash   text
)
LANGUAGE plpgsql
STABLE
SET search_path = ''
AS $fn$
DECLARE
    r          public.consents%ROWTYPE;
    prev_hash  text;
    recomputed text;
BEGIN
    SELECT * INTO r FROM public.consents c WHERE c.id = p_consent_id;
    IF NOT FOUND THEN
        RETURN;  -- no rows: the caller reports "not found"
    END IF;

    recomputed := public.sha256_hex(
        r.prev_hash || '|' || public.consent_canonical_payload(r)
    );

    -- Does this row's stored prev_hash match the record_hash of the row that
    -- actually precedes it? This catches a row being deleted from in front of
    -- it, which a content-only check would miss.
    SELECT c.record_hash INTO prev_hash
    FROM public.consents c
    WHERE c.seq < r.seq
    ORDER BY c.seq DESC
    LIMIT 1;

    consent_id     := r.id;
    seq            := r.seq;
    content_intact := (recomputed = r.record_hash);
    links_to_prev  := (r.prev_hash = COALESCE(prev_hash, repeat('0', 64)));
    stored_hash    := r.record_hash;
    computed_hash  := recomputed;
    RETURN NEXT;
END;
$fn$;

COMMENT ON FUNCTION public.verify_consent_record(uuid) IS
    'Verifies one consent row: content integrity and its link to the previous '
    'row. Does not prove the whole chain - use verify_consent_chain() for that.';


-- -----------------------------------------------------------------------------
-- Chain summary
-- -----------------------------------------------------------------------------
-- Lets a verification endpoint report how much was actually checked. "No breaks
-- found" is a far weaker statement over three rows than over three million, and
-- a report that omits the count invites that ambiguity.

CREATE OR REPLACE FUNCTION public.chain_summary()
RETURNS TABLE (
    chain_name  text,
    row_count   bigint,
    first_seq   bigint,
    last_seq    bigint
)
LANGUAGE sql
STABLE
SET search_path = ''
AS $fn$
    SELECT 'consents'::text, count(*)::bigint,
           min(c.seq)::bigint, max(c.seq)::bigint
    FROM public.consents c
    UNION ALL
    SELECT 'audit_log'::text, count(*)::bigint,
           min(a.seq)::bigint, max(a.seq)::bigint
    FROM public.audit_log a;
$fn$;


-- -----------------------------------------------------------------------------
-- Privileges (see 0007 - PUBLIC gets EXECUTE on new functions by default)
-- -----------------------------------------------------------------------------
REVOKE ALL ON FUNCTION public.verify_consent_record(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.chain_summary()             FROM PUBLIC;

GRANT EXECUTE ON FUNCTION public.verify_consent_record(uuid) TO service_role;
GRANT EXECUTE ON FUNCTION public.chain_summary()             TO service_role;


-- -----------------------------------------------------------------------------
-- Index supporting keyset pagination of the audit trail
-- -----------------------------------------------------------------------------
-- The trail is paginated on seq rather than by offset: seq is monotonic and the
-- table is append-only, so a cursor on it cannot drift or skip rows the way an
-- offset can when rows are inserted mid-page.

CREATE INDEX IF NOT EXISTS audit_log_company_seq_idx
    ON public.audit_log (company_id, seq DESC);
CREATE INDEX IF NOT EXISTS audit_log_transfer_seq_idx
    ON public.audit_log (transfer_id, seq DESC)
    WHERE transfer_id IS NOT NULL;
