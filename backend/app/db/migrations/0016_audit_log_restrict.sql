-- =============================================================================
-- 0016 - say what the audit log actually does when a company is deleted
-- =============================================================================
-- audit_log.company_id and audit_log.transfer_id were declared ON DELETE SET
-- NULL. That could never run. Nulling a column is an UPDATE, and the
-- audit_log_no_mutation trigger rejects every UPDATE and DELETE on this table,
-- so a delete failed with a trigger error rather than a policy:
--
--     Table public.audit_log is append-only; UPDATE is not permitted
--
-- The trigger is right to refuse. audit_canonical_payload() hashes company_id
-- and transfer_id into record_hash, so nulling either would leave the stored
-- hash no longer matching the row, and verify_audit_chain() would report
-- "record content was altered" on those rows for ever. That report is
-- indistinguishable from genuine tampering - which would mean routine
-- housekeeping could manufacture evidence of an attack.
--
-- So the declaration was the thing that was wrong. It stated an intent the
-- database forbids, and the next person to read it would have believed it.
--
-- RESTRICT changes no behaviour. Deleting a company with audit history was
-- already impossible; this makes the refusal a stated rule enforced at the
-- right layer, with an error that names a constraint rather than a trigger.
-- It also makes this table consistent with every neighbour that references
-- companies or transfers: employees_ref, transfers and consents all already
-- use RESTRICT.
--
-- WHAT THIS DOES NOT DO
-- ---------------------
-- It does not make companies harder to remove than they already were, and
-- dropping these foreign keys would not have made them easier: transfers and
-- consents refuse the same delete independently, and consents are the legal
-- evidence least appropriate to make deletable.
--
-- It does not affect erasure of PERSONAL data, which is what the DPDP
-- actually requires. A company is not a Data Principal. The personal data
-- lives in employees_ref, erased by purge_employee_references(), and in
-- company_users, which CASCADEs. Neither needs a company row deleted.
--
-- Retiring a company is a STATUS change, not a delete: company_status has
-- 'deactivated' ("permanently offboarded") for exactly this, reached through
-- the admin review path, which records a reason and an audit entry. Deleting
-- the row would destroy the accountability record the platform exists to
-- produce.
-- =============================================================================


ALTER TABLE public.audit_log
    DROP CONSTRAINT IF EXISTS audit_log_company_id_fkey;

ALTER TABLE public.audit_log
    ADD CONSTRAINT audit_log_company_id_fkey
        FOREIGN KEY (company_id) REFERENCES public.companies (id)
        ON DELETE RESTRICT;

ALTER TABLE public.audit_log
    DROP CONSTRAINT IF EXISTS audit_log_transfer_id_fkey;

ALTER TABLE public.audit_log
    ADD CONSTRAINT audit_log_transfer_id_fkey
        FOREIGN KEY (transfer_id) REFERENCES public.transfers (id)
        ON DELETE RESTRICT;


-- RESTRICT reports the constraint name and nothing else, so the reason is
-- recorded where someone hitting the error will look for it.
COMMENT ON CONSTRAINT audit_log_company_id_fkey ON public.audit_log IS
    'RESTRICT, deliberately: audit entries outlive the company they describe. '
    'company_id is hashed into record_hash, so nulling it on delete would '
    'break the chain in a way indistinguishable from tampering. To retire a '
    'company, set status to deactivated through the admin review path; do not '
    'delete the row.';

COMMENT ON CONSTRAINT audit_log_transfer_id_fkey ON public.audit_log IS
    'RESTRICT, deliberately: see audit_log_company_id_fkey. transfer_id is '
    'hashed into record_hash for the same reason, and a transfer''s history is '
    'the record of what was done with an employee''s documents.';
