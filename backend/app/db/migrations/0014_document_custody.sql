-- =============================================================================
-- 0014 - document custody (browser upload path)
-- =============================================================================
-- Until now the platform never held document bytes: the releasing company's HR
-- system pushed files straight to the receiving company's endpoint, and these
-- rows recorded only checksums. A company without an integration therefore could
-- not complete a transfer at all.
--
-- These columns describe bytes the platform is briefly holding on that company's
-- behalf. They are deliberately additive: every existing column, constraint and
-- trigger keeps its current meaning, because the checksum pair is evidence and
-- rewriting how it works would invalidate what is already recorded.
--
-- WHAT DELETION MEANS HERE
-- ------------------------
-- Consent notice v2.0.0 promises the employee that files are deleted once the
-- receiving company has them, and in any case within a fixed number of days.
-- Deleting the object in storage is most of that promise but not all of it:
-- object stores have versioning, replication and backups, and "we asked it to
-- delete" is not the same claim as "it is gone".
--
-- So deletion here destroys the key as well, enforced by a CHECK rather than
-- left to the code path that happens to run. A row marked deleted cannot be
-- holding wrapped key material, which means any copy of the ciphertext that
-- outlives the delete - in a backup, a replica, a snapshot - is undecryptable
-- by us or by anyone who takes our database.
-- =============================================================================


ALTER TABLE public.transfer_documents
    -- Opaque object key. Never a filename: a filename chosen by HR routinely
    -- contains the employee's name, which would put personal data into a path
    -- that appears in storage logs and error messages.
    ADD COLUMN IF NOT EXISTS storage_path text,

    -- The per-file data key, encrypted under the master key (AES-256-GCM),
    -- packed as nonce || ciphertext and base64-encoded.
    --
    -- Per file rather than one key for everything, so the master key can be
    -- rotated by re-wrapping keys instead of re-encrypting every document, and
    -- so one exposed data key exposes exactly one document.
    ADD COLUMN IF NOT EXISTS storage_key_wrapped text,

    -- Nonce for the DOCUMENT ciphertext, base64. Distinct from the nonce inside
    -- storage_key_wrapped, which belongs to the key-wrapping operation.
    ADD COLUMN IF NOT EXISTS storage_nonce text,

    -- Size of the plaintext we accepted, for quota and for reporting. The
    -- ciphertext is slightly larger; this is the number a human means.
    ADD COLUMN IF NOT EXISTS storage_bytes bigint,

    ADD COLUMN IF NOT EXISTS uploaded_at timestamptz,
    -- company_users.id or company_api_keys.id, matching audit_log.actor_id.
    -- No foreign key, for the same reason audit_log.actor_id has none: the row
    -- must outlive the credential that created it.
    ADD COLUMN IF NOT EXISTS uploaded_by uuid,

    -- When the receiving company actually took delivery of the bytes.
    --
    -- Deliberately NOT receiver_checksum. That column is one half of a pair
    -- whose value comes from two parties measuring independently; filling it in
    -- with a number the platform computed from its own stored bytes would make
    -- every comparison trivially succeed and quietly turn evidence into
    -- decoration. Collection is a fact about delivery, not a corroboration.
    ADD COLUMN IF NOT EXISTS collected_at timestamptz,

    ADD COLUMN IF NOT EXISTS bytes_deleted_at timestamptz,
    -- Why the bytes went: 'collected', 'withdrawn', 'expired', 'failed'.
    ADD COLUMN IF NOT EXISTS bytes_delete_reason text;


-- -----------------------------------------------------------------------------
-- Constraints
-- -----------------------------------------------------------------------------

DO $$ BEGIN
    ALTER TABLE public.transfer_documents
        -- Custody is all-or-nothing. A path without key material is either
        -- undecryptable data we are storing for no reason, or a bug that lost
        -- the key; both should be impossible rather than merely unlikely.
        ADD CONSTRAINT transfer_documents_custody_complete
            CHECK (
                storage_path IS NULL
                OR (
                    storage_nonce IS NOT NULL
                    AND storage_bytes IS NOT NULL
                    AND uploaded_at IS NOT NULL
                )
            );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    ALTER TABLE public.transfer_documents
        -- Crypto-shredding, enforced. A deleted row may not still hold the key
        -- that would decrypt a surviving copy of the ciphertext.
        ADD CONSTRAINT transfer_documents_deleted_has_no_key
            CHECK (bytes_deleted_at IS NULL OR storage_key_wrapped IS NULL);
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    ALTER TABLE public.transfer_documents
        -- While the bytes are live, the key must be present - otherwise the
        -- document cannot be delivered and nobody would discover that until a
        -- receiving company tried to collect it.
        ADD CONSTRAINT transfer_documents_live_has_key
            CHECK (
                storage_path IS NULL
                OR bytes_deleted_at IS NOT NULL
                OR storage_key_wrapped IS NOT NULL
            );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    ALTER TABLE public.transfer_documents
        -- 25 MB. The existing checksum columns permit 100 MB because they
        -- describe a file someone else is storing; this describes a file WE are
        -- storing, streaming through a small instance, and holding in a free-
        -- tier bucket. An employment document larger than this is a scan
        -- setting, not a record.
        ADD CONSTRAINT transfer_documents_storage_bytes_sane
            CHECK (storage_bytes IS NULL
                   OR (storage_bytes > 0 AND storage_bytes <= 26214400));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    ALTER TABLE public.transfer_documents
        ADD CONSTRAINT transfer_documents_delete_reason_known
            CHECK (
                bytes_delete_reason IS NULL
                OR bytes_delete_reason IN
                   ('collected', 'withdrawn', 'expired', 'failed')
            );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    ALTER TABLE public.transfer_documents
        -- A deletion must say why. The reason is what the retention story is
        -- made of when someone asks why a document is no longer here.
        ADD CONSTRAINT transfer_documents_deleted_has_reason
            CHECK (bytes_deleted_at IS NULL OR bytes_delete_reason IS NOT NULL);
EXCEPTION WHEN duplicate_object THEN NULL; END $$;


-- -----------------------------------------------------------------------------
-- Indexes
-- -----------------------------------------------------------------------------

-- The retention sweep's query: bytes still held, oldest first. Partial, because
-- the overwhelming majority of rows will have nothing in custody.
CREATE INDEX IF NOT EXISTS transfer_documents_custody_idx
    ON public.transfer_documents (uploaded_at)
    WHERE storage_path IS NOT NULL AND bytes_deleted_at IS NULL;


COMMENT ON COLUMN public.transfer_documents.storage_path IS
    'Opaque object key for bytes held in transit. Never derived from a filename.';
COMMENT ON COLUMN public.transfer_documents.storage_key_wrapped IS
    'Per-file data key encrypted under the master key. NULL once deleted, so a '
    'surviving ciphertext cannot be read.';
COMMENT ON COLUMN public.transfer_documents.collected_at IS
    'When the receiving company took the bytes. Not a checksum: the pair is '
    'evidence from two independent parties and must stay that way.';
