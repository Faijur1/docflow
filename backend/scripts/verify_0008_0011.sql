-- Targeted functional verification of migrations 0008-0011.
-- Every check RAISEs PASS or FAIL as a notice.

-- =============== 0009: reconcile trigger ===============
DO $$
DECLARE
    tid uuid := '44444444-4444-4444-4444-444444444444';
    st  text;
BEGIN
    DELETE FROM public.transfer_documents WHERE transfer_id = tid;

    -- Sender reports only -> 'delivered'
    INSERT INTO public.transfer_documents (transfer_id, document_type, sender_checksum,
        sender_size_bytes, sent_at)
    VALUES (tid, 'experience_letter', repeat('a',64), 1024, now());
    SELECT status INTO st FROM public.transfer_documents
        WHERE transfer_id=tid AND document_type='experience_letter';
    IF st = 'delivered' THEN RAISE NOTICE 'PASS 0009 reconcile: sender-only -> delivered';
    ELSE RAISE NOTICE 'FAIL 0009 reconcile: expected delivered, got %', st; END IF;

    -- Matching receiver report -> 'confirmed'
    UPDATE public.transfer_documents
       SET receiver_checksum = repeat('a',64), receiver_size_bytes = 1024, received_at = now()
     WHERE transfer_id=tid AND document_type='experience_letter';
    SELECT status INTO st FROM public.transfer_documents
        WHERE transfer_id=tid AND document_type='experience_letter';
    IF st = 'confirmed' THEN RAISE NOTICE 'PASS 0009 reconcile: matching checksums -> confirmed';
    ELSE RAISE NOTICE 'FAIL 0009 reconcile: expected confirmed, got %', st; END IF;

    -- Differing checksums -> 'mismatched'
    INSERT INTO public.transfer_documents (transfer_id, document_type, sender_checksum,
        sender_size_bytes, sent_at)
    VALUES (tid, 'form_16', repeat('b',64), 2048, now());
    UPDATE public.transfer_documents
       SET receiver_checksum = repeat('c',64), receiver_size_bytes = 2048, received_at = now()
     WHERE transfer_id=tid AND document_type='form_16';
    SELECT status INTO st FROM public.transfer_documents
        WHERE transfer_id=tid AND document_type='form_16';
    IF st = 'mismatched' THEN RAISE NOTICE 'PASS 0009 reconcile: differing checksums -> mismatched';
    ELSE RAISE NOTICE 'FAIL 0009 reconcile: expected mismatched, got %', st; END IF;
END $$;

-- =============== 0009: report-finality guard trigger ===============
DO $$
DECLARE tid uuid := '44444444-4444-4444-4444-444444444444';
BEGIN
    UPDATE public.transfer_documents SET sender_checksum = repeat('9',64)
     WHERE transfer_id=tid AND document_type='experience_letter';
    RAISE NOTICE 'FAIL 0009 guard: sender checksum was rewritten';
EXCEPTION WHEN restrict_violation THEN
    RAISE NOTICE 'PASS 0009 guard: sender report is final';
END $$;

DO $$
DECLARE tid uuid := '44444444-4444-4444-4444-444444444444';
BEGIN
    UPDATE public.transfer_documents SET document_type = 'salary_slip'
     WHERE transfer_id=tid AND document_type='form_16';
    RAISE NOTICE 'FAIL 0009 guard: receipt was re-pointed';
EXCEPTION WHEN restrict_violation THEN
    RAISE NOTICE 'PASS 0009 guard: receipt cannot be re-pointed';
END $$;

-- =============== 0010: consented -> expired transition ===============
DO $$
DECLARE
    t2 uuid := '77777777-7777-7777-7777-777777777777';
    st text;
BEGIN
    DELETE FROM public.transfers WHERE id = t2;
    INSERT INTO public.transfers (id, from_company_id, to_company_id, employee_ref_id,
        requested_documents)
    VALUES (t2, '11111111-1111-1111-1111-111111111111',
                '22222222-2222-2222-2222-222222222222',
                '33333333-3333-3333-3333-333333333333',
            ARRAY['experience_letter']::public.document_type[]);

    UPDATE public.transfers SET status='consent_pending' WHERE id=t2;

    INSERT INTO public.consents (transfer_id, employee_ref_id, scope_documents,
        granted_to_company_id, consent_text_version, consent_text,
        verification_method, verified_at)
    VALUES (t2, '33333333-3333-3333-3333-333333333333',
        ARRAY['experience_letter']::public.document_type[],
        '22222222-2222-2222-2222-222222222222', 'v1.0.0',
        repeat('I consent to the transfer. ',3), 'email_otp', now());

    UPDATE public.transfers SET status='consented' WHERE id=t2;
    UPDATE public.transfers SET status='expired'   WHERE id=t2;

    SELECT status INTO st FROM public.transfers WHERE id=t2;
    IF st = 'expired' THEN RAISE NOTICE 'PASS 0010 transition: consented -> expired allowed';
    ELSE RAISE NOTICE 'FAIL 0010 transition: got %', st; END IF;
END $$;

-- 0010 must not have loosened anything else
DO $$
DECLARE t2 uuid := '77777777-7777-7777-7777-777777777777';
BEGIN
    UPDATE public.transfers SET status='in_progress' WHERE id=t2;
    RAISE NOTICE 'FAIL 0010 transition: expired is not terminal';
EXCEPTION WHEN check_violation THEN
    RAISE NOTICE 'PASS 0010 transition: expired remains terminal';
END $$;

-- =============== 0010: redaction completeness constraint ===============
DO $$
DECLARE eid uuid := '33333333-3333-3333-3333-333333333333';
BEGIN
    UPDATE public.employees_ref SET redacted_at = now() WHERE id = eid;
    RAISE NOTICE 'FAIL 0010 redaction: half-finished redaction accepted';
EXCEPTION WHEN check_violation THEN
    RAISE NOTICE 'PASS 0010 redaction: incomplete redaction rejected';
END $$;
