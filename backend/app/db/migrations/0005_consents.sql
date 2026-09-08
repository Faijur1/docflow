-- =============================================================================
-- 0005 - consents  (APPEND-ONLY, HASH-CHAINED)
-- =============================================================================
-- This table is the legal backbone of the platform. Under India's DPDP Act 2023
-- a data fiduciary must be able to demonstrate, on demand, that valid consent
-- was obtained (s.6(9)) and that the notice shown to the data principal was
-- clear and specific (s.5).
--
-- Design consequences:
--
--   1. IMMUTABLE. UPDATE and DELETE are rejected by trigger. A consent record
--      is evidence; evidence that can be edited is not evidence.
--
--   2. WITHDRAWAL IS AN INSERT. DPDP s.6(6) gives the employee the right to
--      withdraw consent at any time. Because rows never change, a withdrawal is
--      a new row with kind = 'withdrawal' pointing at the grant it supersedes.
--      Effective consent is computed by public.has_active_consent(), never
--      stored as a mutable flag.
--
--   3. HASH-CHAINED. Each row stores record_hash = SHA256(prev_hash || the
--      canonical content of this row). Deleting or altering any historical row
--      breaks every hash after it, and public.verify_consent_chain() reports
--      exactly where. This makes tampering detectable even by someone with
--      database-owner privileges.
--
--   4. SELF-CONTAINED EVIDENCE. The row snapshots the exact consent text and
--      version shown to the employee, so we can prove what they agreed to years
--      later even after the wording has changed.
-- =============================================================================

CREATE TABLE IF NOT EXISTS public.consents (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    -- Monotonic position in the hash chain. IDENTITY (not serial) so it cannot
    -- be overridden by an INSERT that supplies its own value.
    seq                 bigint GENERATED ALWAYS AS IDENTITY,

    transfer_id         uuid NOT NULL
                        REFERENCES public.transfers (id) ON DELETE RESTRICT,
    employee_ref_id     uuid NOT NULL
                        REFERENCES public.employees_ref (id) ON DELETE RESTRICT,

    kind                public.consent_kind NOT NULL DEFAULT 'grant',
    -- For a withdrawal: the grant being revoked. NULL for a grant.
    supersedes_id       uuid REFERENCES public.consents (id) ON DELETE RESTRICT,

    -- --- What exactly was consented to -------------------------------------
    -- Must be a subset of the parent transfer's requested_documents; enforced
    -- by trigger below. Consent is specific, never blanket.
    scope_documents     public.document_type[] NOT NULL,
    -- The company permitted to receive the documents, recorded explicitly so
    -- the grant cannot be silently re-pointed at a different recipient.
    granted_to_company_id uuid NOT NULL
                        REFERENCES public.companies (id) ON DELETE RESTRICT,

    -- --- Evidence of the notice shown --------------------------------------
    -- Version identifier of the consent notice template, e.g. 'v1.2.0'.
    consent_text_version text NOT NULL,
    -- Verbatim snapshot of the notice the employee actually saw.
    consent_text        text NOT NULL,
    -- Language the notice was presented in (DPDP s.5(3) requires the principal
    -- be offered the notice in any language in the Eighth Schedule).
    consent_language    text NOT NULL DEFAULT 'en',

    -- --- Evidence of who granted it ----------------------------------------
    verification_method public.consent_verification_method NOT NULL,
    -- Set when the OTP / e-sign challenge was successfully completed.
    verified_at         timestamptz NOT NULL,
    -- Opaque reference to the verification provider's record (OTP session id,
    -- e-sign transaction id). Not a secret and not reusable as a credential.
    verification_ref    text,

    -- Network context, retained as evidence of the circumstances of consent.
    -- inet holds IPv4 and IPv6 natively and rejects malformed input.
    ip_address          inet,
    user_agent          text,

    -- --- Validity window ----------------------------------------------------
    granted_at          timestamptz NOT NULL DEFAULT now(),
    -- Consent is time-bound; an open-ended grant is hard to defend.
    expires_at          timestamptz,

    -- --- Tamper-evident chain ----------------------------------------------
    -- Hash of the preceding row. The first row uses 64 zeroes as the genesis.
    prev_hash           text NOT NULL,
    record_hash         text NOT NULL,

    created_at          timestamptz NOT NULL DEFAULT now(),

    -- --- Constraints -------------------------------------------------------
    CONSTRAINT consents_scope_non_empty
        CHECK (array_length(scope_documents, 1) BETWEEN 1 AND 20),
    CONSTRAINT consents_scope_no_nulls
        CHECK (array_position(scope_documents, NULL) IS NULL),
    CONSTRAINT consents_text_version_format
        CHECK (consent_text_version ~ '^v[0-9]+\.[0-9]+\.[0-9]+$'),
    CONSTRAINT consents_text_present
        CHECK (char_length(consent_text) BETWEEN 20 AND 20000),
    -- ISO 639-1, optionally with a script/region subtag.
    CONSTRAINT consents_language_format
        CHECK (consent_language ~ '^[a-z]{2}(-[A-Za-z0-9]{2,8})?$'),
    CONSTRAINT consents_user_agent_len
        CHECK (user_agent IS NULL OR char_length(user_agent) <= 512),
    CONSTRAINT consents_verification_ref_len
        CHECK (verification_ref IS NULL OR char_length(verification_ref) <= 200),
    CONSTRAINT consents_expiry_after_grant
        CHECK (expires_at IS NULL OR expires_at > granted_at),
    -- A withdrawal must name what it withdraws; a grant must not.
    CONSTRAINT consents_supersedes_consistency
        CHECK ((kind = 'withdrawal') = (supersedes_id IS NOT NULL)),
    CONSTRAINT consents_prev_hash_format
        CHECK (prev_hash ~ '^[a-f0-9]{64}$'),
    CONSTRAINT consents_record_hash_format
        CHECK (record_hash ~ '^[a-f0-9]{64}$')
);

-- One live grant per transfer. A second grant for the same transfer is a bug,
-- not a legitimate state; withdrawals are exempt because there may be one per
-- grant.
CREATE UNIQUE INDEX IF NOT EXISTS consents_one_grant_per_transfer
    ON public.consents (transfer_id) WHERE kind = 'grant';
-- A given grant can be withdrawn only once.
CREATE UNIQUE INDEX IF NOT EXISTS consents_one_withdrawal_per_grant
    ON public.consents (supersedes_id) WHERE supersedes_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS consents_seq_key
    ON public.consents (seq);
CREATE UNIQUE INDEX IF NOT EXISTS consents_record_hash_key
    ON public.consents (record_hash);

CREATE INDEX IF NOT EXISTS consents_transfer_idx
    ON public.consents (transfer_id);
CREATE INDEX IF NOT EXISTS consents_employee_idx
    ON public.consents (employee_ref_id, granted_at DESC);
-- Sweep for grants that lapse without being used.
CREATE INDEX IF NOT EXISTS consents_expiry_idx
    ON public.consents (expires_at) WHERE expires_at IS NOT NULL;


-- -----------------------------------------------------------------------------
-- Canonical serialisation for hashing
-- -----------------------------------------------------------------------------
-- The field order and separator here are part of the evidentiary format. If you
-- ever change this function, existing hashes stop verifying - version the
-- function instead of editing it in place.

CREATE OR REPLACE FUNCTION public.consent_canonical_payload(row_in public.consents)
RETURNS text
LANGUAGE sql
IMMUTABLE
SET search_path = ''
AS $fn$
    SELECT concat_ws('|',
        row_in.id::text,
        row_in.transfer_id::text,
        row_in.employee_ref_id::text,
        row_in.kind::text,
        COALESCE(row_in.supersedes_id::text, ''),
        array_to_string(row_in.scope_documents, ','),
        row_in.granted_to_company_id::text,
        row_in.consent_text_version,
        public.sha256_hex(row_in.consent_text),
        row_in.consent_language,
        row_in.verification_method::text,
        to_char(row_in.verified_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.USOF'),
        COALESCE(row_in.verification_ref, ''),
        COALESCE(host(row_in.ip_address), ''),
        COALESCE(row_in.user_agent, ''),
        to_char(row_in.granted_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.USOF'),
        COALESCE(to_char(row_in.expires_at AT TIME ZONE 'UTC',
                         'YYYY-MM-DD"T"HH24:MI:SS.USOF'), '')
    );
$fn$;


-- -----------------------------------------------------------------------------
-- Insert trigger: validate scope, then seal the row into the chain
-- -----------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.tg_consents_seal()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $fn$
DECLARE
    parent_transfer public.transfers%ROWTYPE;
    last_hash       text;
BEGIN
    SELECT * INTO parent_transfer
    FROM public.transfers
    WHERE id = NEW.transfer_id
    FOR SHARE;   -- pin the parent so its scope cannot shift under us

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Consent references unknown transfer %', NEW.transfer_id
            USING ERRCODE = 'foreign_key_violation';
    END IF;

    -- Consent must be for the employee the transfer is actually about.
    IF NEW.employee_ref_id <> parent_transfer.employee_ref_id THEN
        RAISE EXCEPTION
            'Consent employee does not match transfer % employee', NEW.transfer_id
            USING ERRCODE = 'check_violation';
    END IF;

    -- The recipient named in the consent must be the transfer's recipient.
    IF NEW.granted_to_company_id <> parent_transfer.to_company_id THEN
        RAISE EXCEPTION
            'Consent recipient does not match transfer % recipient', NEW.transfer_id
            USING ERRCODE = 'check_violation';
    END IF;

    -- Consent may narrow the request but never widen it: no document type may
    -- be consented to that was not requested.
    IF NOT (NEW.scope_documents <@ parent_transfer.requested_documents) THEN
        RAISE EXCEPTION
            'Consent scope exceeds what transfer % requested', NEW.transfer_id
            USING ERRCODE = 'check_violation';
    END IF;

    -- A withdrawal must supersede a grant on the same transfer.
    IF NEW.kind = 'withdrawal' THEN
        PERFORM 1 FROM public.consents
        WHERE id = NEW.supersedes_id
          AND transfer_id = NEW.transfer_id
          AND kind = 'grant';
        IF NOT FOUND THEN
            RAISE EXCEPTION
                'Withdrawal % must supersede a grant on the same transfer', NEW.id
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;

    -- --- Seal into the hash chain ------------------------------------------
    -- Serialise chain appends. Without this lock two concurrent inserts could
    -- read the same prev_hash and fork the chain.
    PERFORM pg_advisory_xact_lock(hashtext('public.consents.chain'));

    SELECT c.record_hash INTO last_hash
    FROM public.consents c
    ORDER BY c.seq DESC
    LIMIT 1;

    NEW.prev_hash := COALESCE(last_hash, repeat('0', 64));
    NEW.record_hash := public.sha256_hex(
        NEW.prev_hash || '|' || public.consent_canonical_payload(NEW)
    );

    RETURN NEW;
END;
$fn$;

DROP TRIGGER IF EXISTS consents_seal ON public.consents;
CREATE TRIGGER consents_seal
    BEFORE INSERT ON public.consents
    FOR EACH ROW EXECUTE FUNCTION public.tg_consents_seal();

-- Append-only enforcement.
DROP TRIGGER IF EXISTS consents_no_mutation ON public.consents;
CREATE TRIGGER consents_no_mutation
    BEFORE UPDATE OR DELETE ON public.consents
    FOR EACH ROW EXECUTE FUNCTION public.tg_reject_mutation();


-- -----------------------------------------------------------------------------
-- Chain verification
-- -----------------------------------------------------------------------------
-- Run periodically (and before producing consent evidence for a regulator).
-- Returns one row per break; an empty result means the chain is intact.

CREATE OR REPLACE FUNCTION public.verify_consent_chain()
RETURNS TABLE (seq bigint, consent_id uuid, problem text)
LANGUAGE plpgsql
STABLE
SET search_path = ''
AS $fn$
DECLARE
    r           public.consents%ROWTYPE;
    expected    text := repeat('0', 64);
    recomputed  text;
BEGIN
    FOR r IN SELECT * FROM public.consents ORDER BY public.consents.seq ASC LOOP
        IF r.prev_hash <> expected THEN
            seq := r.seq; consent_id := r.id;
            problem := format('prev_hash mismatch: expected %s, found %s',
                              expected, r.prev_hash);
            RETURN NEXT;
        END IF;

        recomputed := public.sha256_hex(
            r.prev_hash || '|' || public.consent_canonical_payload(r)
        );
        IF recomputed <> r.record_hash THEN
            seq := r.seq; consent_id := r.id;
            problem := format('record_hash mismatch: row content was altered '
                              '(expected %s, stored %s)', recomputed, r.record_hash);
            RETURN NEXT;
        END IF;

        expected := r.record_hash;
    END LOOP;
END;
$fn$;


-- -----------------------------------------------------------------------------
-- Effective consent
-- -----------------------------------------------------------------------------
-- The single source of truth for "may this transfer proceed right now?".
-- Consent is active only if it was granted, has not been withdrawn, and has not
-- expired.

CREATE OR REPLACE FUNCTION public.has_active_consent(p_transfer_id uuid)
RETURNS boolean
LANGUAGE sql
STABLE
SET search_path = ''
AS $fn$
    SELECT EXISTS (
        SELECT 1
        FROM public.consents g
        WHERE g.transfer_id = p_transfer_id
          AND g.kind = 'grant'
          AND (g.expires_at IS NULL OR g.expires_at > now())
          AND NOT EXISTS (
              SELECT 1 FROM public.consents w
              WHERE w.supersedes_id = g.id AND w.kind = 'withdrawal'
          )
    );
$fn$;

COMMENT ON FUNCTION public.has_active_consent(uuid) IS
    'True when the transfer holds a granted, unwithdrawn, unexpired consent.';


-- -----------------------------------------------------------------------------
-- Consent gate on the transfer lifecycle
-- -----------------------------------------------------------------------------
-- Defence in depth: even if the application forgets to check, the database will
-- not let a transfer begin executing without live consent.

CREATE OR REPLACE FUNCTION public.tg_transfers_require_consent()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $fn$
BEGIN
    IF NEW.status IN ('consented', 'in_progress')
       AND NOT public.has_active_consent(NEW.id) THEN
        RAISE EXCEPTION
            'Transfer % cannot enter status % without active employee consent',
            NEW.id, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$fn$;

DROP TRIGGER IF EXISTS transfers_require_consent ON public.transfers;
CREATE TRIGGER transfers_require_consent
    BEFORE UPDATE OF status ON public.transfers
    FOR EACH ROW
    WHEN (NEW.status IN ('consented', 'in_progress'))
    EXECUTE FUNCTION public.tg_transfers_require_consent();

COMMENT ON TABLE public.consents IS
    'Append-only, hash-chained employee consent records. Never updated or deleted.';
