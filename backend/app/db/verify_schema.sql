\set ON_ERROR_STOP on
\pset pager off

-- ============ 1. RLS posture ============
\echo '--- 1. RLS posture (all must be t / t / 0) ---'
SELECT * FROM public.v_rls_posture ORDER BY table_name;

-- ============ seed ============
INSERT INTO public.companies (id, legal_name, contact_email, status, verified_at)
VALUES ('11111111-1111-1111-1111-111111111111','Old Employer Pvt Ltd','hr@old.example','verified',now()),
       ('22222222-2222-2222-2222-222222222222','New Employer Pvt Ltd','hr@new.example','verified',now());

INSERT INTO public.employees_ref (id, full_name, email, email_hash, source_company_id)
VALUES ('33333333-3333-3333-3333-333333333333','Asha Menon','asha@mail.example',
        repeat('a',64), '11111111-1111-1111-1111-111111111111');

INSERT INTO public.transfers (id, from_company_id, to_company_id, employee_ref_id, requested_documents)
VALUES ('44444444-4444-4444-4444-444444444444',
        '11111111-1111-1111-1111-111111111111',
        '22222222-2222-2222-2222-222222222222',
        '33333333-3333-3333-3333-333333333333',
        ARRAY['experience_letter','form_16']::public.document_type[]);

-- ============ 2. lifecycle guard ============
\echo '--- 2a. illegal jump requested -> completed must FAIL ---'
DO $$ BEGIN
    UPDATE public.transfers SET status='completed' WHERE id='44444444-4444-4444-4444-444444444444';
    RAISE EXCEPTION 'FAIL: illegal transition was allowed';
EXCEPTION WHEN check_violation THEN RAISE NOTICE 'PASS: illegal transition blocked'; END $$;

\echo '--- 2b. legal step requested -> consent_pending ---'
UPDATE public.transfers SET status='consent_pending' WHERE id='44444444-4444-4444-4444-444444444444';
SELECT status, consent_requested_at IS NOT NULL AS timestamped FROM public.transfers;

\echo '--- 2c. consented WITHOUT consent must FAIL ---'
DO $$ BEGIN
    UPDATE public.transfers SET status='consented' WHERE id='44444444-4444-4444-4444-444444444444';
    RAISE EXCEPTION 'FAIL: consent gate did not fire';
EXCEPTION WHEN check_violation THEN RAISE NOTICE 'PASS: consent gate blocked transition'; END $$;

-- ============ 3. consent scope ============
\echo '--- 3a. consent scope wider than request must FAIL ---'
DO $$ BEGIN
    INSERT INTO public.consents (transfer_id, employee_ref_id, scope_documents,
        granted_to_company_id, consent_text_version, consent_text,
        verification_method, verified_at)
    VALUES ('44444444-4444-4444-4444-444444444444','33333333-3333-3333-3333-333333333333',
        ARRAY['experience_letter','salary_slip']::public.document_type[],
        '22222222-2222-2222-2222-222222222222','v1.0.0',
        repeat('I consent to the transfer. ',3),'email_otp',now());
    RAISE EXCEPTION 'FAIL: over-wide consent accepted';
EXCEPTION WHEN check_violation THEN RAISE NOTICE 'PASS: over-wide consent rejected'; END $$;

\echo '--- 3b. valid consent (narrower than request) ---'
INSERT INTO public.consents (id, transfer_id, employee_ref_id, scope_documents,
    granted_to_company_id, consent_text_version, consent_text,
    verification_method, verified_at, ip_address)
VALUES ('55555555-5555-5555-5555-555555555555',
    '44444444-4444-4444-4444-444444444444','33333333-3333-3333-3333-333333333333',
    ARRAY['experience_letter']::public.document_type[],
    '22222222-2222-2222-2222-222222222222','v1.0.0',
    repeat('I consent to the transfer. ',3),'email_otp',now(),'203.0.113.9');
SELECT public.has_active_consent('44444444-4444-4444-4444-444444444444') AS consent_active;

\echo '--- 3c. now consented -> in_progress -> completed succeeds ---'
UPDATE public.transfers SET status='consented'   WHERE id='44444444-4444-4444-4444-444444444444';
UPDATE public.transfers SET status='in_progress' WHERE id='44444444-4444-4444-4444-444444444444';
UPDATE public.transfers SET status='completed'   WHERE id='44444444-4444-4444-4444-444444444444';
SELECT status, completed_at IS NOT NULL AS done FROM public.transfers;

-- ============ 4. immutability ============
\echo '--- 4a. UPDATE on consents must FAIL ---'
DO $$ BEGIN
    UPDATE public.consents SET consent_text='tampered' WHERE id='55555555-5555-5555-5555-555555555555';
    RAISE EXCEPTION 'FAIL: consent was updated';
EXCEPTION WHEN restrict_violation THEN RAISE NOTICE 'PASS: consent UPDATE blocked'; END $$;

\echo '--- 4b. DELETE on consents must FAIL ---'
DO $$ BEGIN
    DELETE FROM public.consents WHERE id='55555555-5555-5555-5555-555555555555';
    RAISE EXCEPTION 'FAIL: consent was deleted';
EXCEPTION WHEN restrict_violation THEN RAISE NOTICE 'PASS: consent DELETE blocked'; END $$;

\echo '--- 4c. changing transfer parties must FAIL ---'
DO $$ BEGIN
    UPDATE public.transfers SET to_company_id='11111111-1111-1111-1111-111111111111'
    WHERE id='44444444-4444-4444-4444-444444444444';
    RAISE EXCEPTION 'FAIL: parties were mutable';
EXCEPTION WHEN restrict_violation THEN RAISE NOTICE 'PASS: transfer parties immutable'; END $$;

-- ============ 5. withdrawal ============
\echo '--- 5. withdrawal revokes consent without mutating the grant ---'
INSERT INTO public.consents (transfer_id, employee_ref_id, kind, supersedes_id,
    scope_documents, granted_to_company_id, consent_text_version, consent_text,
    verification_method, verified_at)
VALUES ('44444444-4444-4444-4444-444444444444','33333333-3333-3333-3333-333333333333',
    'withdrawal','55555555-5555-5555-5555-555555555555',
    ARRAY['experience_letter']::public.document_type[],
    '22222222-2222-2222-2222-222222222222','v1.0.0',
    repeat('I withdraw my consent. ',3),'email_otp',now());
SELECT public.has_active_consent('44444444-4444-4444-4444-444444444444') AS consent_active_after_withdrawal,
       count(*) AS consent_rows FROM public.consents;

-- ============ 6. audit chain ============
\echo '--- 6. audit log chain ---'
INSERT INTO public.audit_log (actor_type, actor_id, company_id, action, entity_type, entity_id, transfer_id)
VALUES ('company_user','66666666-6666-6666-6666-666666666666','22222222-2222-2222-2222-222222222222',
        'transfer.created','transfer','44444444-4444-4444-4444-444444444444','44444444-4444-4444-4444-444444444444'),
       ('employee','33333333-3333-3333-3333-333333333333','11111111-1111-1111-1111-111111111111',
        'consent.granted','consent','55555555-5555-5555-5555-555555555555','44444444-4444-4444-4444-444444444444');
SELECT seq, action, substr(prev_hash,1,8) AS prev, substr(record_hash,1,8) AS hash FROM public.audit_log ORDER BY seq;

\echo '--- 6b. chains verify clean (0 rows each) ---'
SELECT 'consents' AS chain, count(*) AS breaks FROM public.verify_consent_chain()
UNION ALL SELECT 'audit_log', count(*) FROM public.verify_audit_chain();

-- ============ 7. tamper detection ============
\echo '--- 7. superuser tampering (triggers disabled) IS DETECTED ---'
ALTER TABLE public.audit_log DISABLE TRIGGER audit_log_no_mutation;
UPDATE public.audit_log SET action='transfer.viewed' WHERE seq=1;
ALTER TABLE public.audit_log ENABLE TRIGGER audit_log_no_mutation;
SELECT seq, problem FROM public.verify_audit_chain();
