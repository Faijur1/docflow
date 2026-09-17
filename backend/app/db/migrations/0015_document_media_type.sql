-- =============================================================================
-- 0015 - remember what kind of file a held document is
-- =============================================================================
-- The upload path already establishes this: it reads the first bytes and
-- refuses anything that is not one of the accepted formats. That answer was
-- then discarded.
--
-- Collection needs it back, to serve a correct Content-Type. The alternative is
-- re-detecting after decryption, which means decrypting a document in order to
-- answer a question already answered at the point it was accepted - and doing
-- it in the path where being wrong means handing someone a file their browser
-- mishandles.
--
-- Not taken from the uploaded filename or the client's Content-Type header.
-- Both are supplied by the caller, and the whole reason magic bytes are read at
-- upload is that neither can be trusted. This column stores what the file
-- actually was.
-- =============================================================================


ALTER TABLE public.transfer_documents
    ADD COLUMN IF NOT EXISTS media_type text;


DO $$ BEGIN
    ALTER TABLE public.transfer_documents
        -- The accepted set, kept in step with app/core/file_types.py. A value
        -- outside it means something reached storage that the format check
        -- should have refused, and that is worth a constraint violation rather
        -- than a surprising download.
        ADD CONSTRAINT transfer_documents_media_type_known
            CHECK (
                media_type IS NULL
                OR media_type IN ('application/pdf', 'image/png', 'image/jpeg')
            );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    ALTER TABLE public.transfer_documents
        -- Required while bytes are actually held.
        --
        -- Scoped to live custody rather than to any row with a storage_path,
        -- because a purged row keeps its path as a record of where the document
        -- once was and can never acquire a media type retrospectively. Adding
        -- the stricter form would have failed on exactly those rows.
        ADD CONSTRAINT transfer_documents_live_has_media_type
            CHECK (
                storage_path IS NULL
                OR bytes_deleted_at IS NOT NULL
                OR media_type IS NOT NULL
            );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;


COMMENT ON COLUMN public.transfer_documents.media_type IS
    'What the uploaded bytes actually were, from the magic-byte check at upload. '
    'Never derived from a filename or a client-supplied Content-Type.';
