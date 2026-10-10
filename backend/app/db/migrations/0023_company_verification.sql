-- =============================================================================
-- 0023 - which evidence a company is being verified on
-- =============================================================================
-- WHAT ALREADY EXISTED
--
-- Almost all of this. companies.status has run
-- pending_verification -> verified / suspended / deactivated since 0002,
-- registration has always started pending, company_verification_decisions has
-- recorded every admin decision with a reason, and the C-1 fix means an
-- unverified company is refused by 14 endpoints. None of that needed building.
--
-- WHAT WAS MISSING
--
-- Which question the registrant was asked, and therefore what the reviewer
-- should be looking at. A registration from hr@acme.co.in and one from
-- hr@gmail.com arrive in the same queue looking identical, and they are not:
-- one can be asked to prove control of a domain, the other can only be asked
-- for a registration number.
--
-- TWO PATHS, AND WHAT EACH ONE ACTUALLY ESTABLISHES
--
--   'domain'     The registrant's address is on their employer's own domain.
--                A code is sent there, and receiving it sets verified_domain -
--                which proves somebody controls that mailbox. It does NOT
--                prove the company exists, trades, or that this person may
--                act for it.
--
--   'documents'  No corporate domain, which is ordinary for smaller Indian
--                employers. GST or CIN is required instead, and a human reads
--                it.
--
-- MANUAL APPROVAL STAYS ON BOTH. The domain check narrows impersonation of a
-- domain; it is not evidence of a company. So domain_verified_at may be set by
-- code while status stays pending_verification until a person decides.
--
-- RE-RUN THIS FILE AFTER DEPLOYING THE CODE THAT WRITES verification_path
--
-- The backfill below is WHERE verification_path IS NULL, so it is safe to run
-- again and is meant to be. Between this migration landing and the application
-- deploying, registrations are served by code that does not set the column, and
-- those companies end up with a NULL path: they cannot prove a domain (the
-- route refuses them) and they are not in the documents queue either, so they
-- are stuck until the backfill runs again. Observed on a real registration
-- during exactly that window.
-- =============================================================================


ALTER TABLE public.companies
    ADD COLUMN IF NOT EXISTS verification_path text;


DO $$ BEGIN
    ALTER TABLE public.companies
        ADD CONSTRAINT companies_verification_path_known
            CHECK (verification_path IS NULL
                   OR verification_path IN ('domain', 'documents'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    ALTER TABLE public.companies
        -- A registration routed to the documents path must carry a document.
        -- Not enforced for rows that predate this column, and not enforced on
        -- the domain path, where the evidence is the mailbox.
        --
        -- GST or CIN, not both: a sole proprietorship may have GST and no CIN,
        -- and a dormant private limited the reverse.
        ADD CONSTRAINT companies_documents_path_has_evidence
            CHECK (verification_path IS DISTINCT FROM 'documents'
                   OR gstin IS NOT NULL
                   OR cin IS NOT NULL);
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    ALTER TABLE public.companies
        -- A verified domain can only have come from the domain path. Without
        -- this, a documents-path company could end up with verified_domain set
        -- by some later code path and nothing would object.
        ADD CONSTRAINT companies_verified_domain_from_domain_path
            CHECK (verified_domain IS NULL
                   OR verification_path = 'domain');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;


-- Existing rows: derive the path from the contact address they registered
-- with, so the admin queue is not full of nulls. Nothing is marked verified by
-- this - only which question would have been asked.
UPDATE public.companies
   SET verification_path = CASE
       WHEN contact_email ~ '@(gmail|googlemail|yahoo|ymail|rocketmail|outlook|hotmail|live|msn|aol|icloud|me|mac|proton|protonmail|pm|zoho|zohomail|gmx|mail|yandex|rediffmail|rediff|indiatimes|sify|bsnl|airtelmail|vsnl|mailinator|guerrillamail|10minutemail|tempmail|throwawaymail|yopmail|sharklasers|trashmail)\.'
       THEN 'documents'
       ELSE 'domain'
   END
 WHERE verification_path IS NULL;


-- -----------------------------------------------------------------------------
-- The code sent to a corporate address
-- -----------------------------------------------------------------------------
-- Its own table rather than columns on companies, for the same reason consent
-- OTPs live on consent_tokens: a code has attempts, sends, an expiry and a
-- lifecycle, and spreading five of those across a table that is mostly
-- long-lived company facts makes both harder to read.
CREATE TABLE IF NOT EXISTS public.company_domain_verifications (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    company_id      uuid NOT NULL
                    REFERENCES public.companies (id) ON DELETE RESTRICT,
    -- Whose mailbox is being checked. No foreign key, matching
    -- audit_log.actor_id: the record should survive the account.
    company_user_id uuid,

    -- The domain this code would prove control of, captured at issue time so
    -- a later change to the company's claim cannot retroactively change what
    -- an accepted code attested to.
    domain          text NOT NULL,
    -- The address it was sent to, so a reviewer can see where the proof came
    -- from. This is a company contact address, not an employee's.
    sent_to         text NOT NULL,

    otp_hash        text NOT NULL,
    expires_at      timestamptz NOT NULL,
    attempts        smallint NOT NULL DEFAULT 0,

    verified_at     timestamptz,
    invalidated_at  timestamptz,
    invalidation_reason text,

    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT company_domain_verifications_otp_hash_format
        CHECK (otp_hash ~ '^[a-f0-9]{64}$'),
    CONSTRAINT company_domain_verifications_domain_format
        CHECK (domain ~ '^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$'),
    CONSTRAINT company_domain_verifications_sent_to_lowercase
        CHECK (sent_to = lower(sent_to)),
    CONSTRAINT company_domain_verifications_attempts_sane
        CHECK (attempts >= 0 AND attempts <= 100),
    -- A code cannot be both accepted and killed.
    CONSTRAINT company_domain_verifications_one_outcome
        CHECK (verified_at IS NULL OR invalidated_at IS NULL),
    CONSTRAINT company_domain_verifications_reason_len
        CHECK (invalidation_reason IS NULL
               OR char_length(invalidation_reason) <= 100)
);


-- At most one live code per company. A second request supersedes the first,
-- rather than leaving two working codes where only one is the one the
-- registrant is looking at.
CREATE UNIQUE INDEX IF NOT EXISTS company_domain_verifications_one_live
    ON public.company_domain_verifications (company_id)
    WHERE verified_at IS NULL AND invalidated_at IS NULL;

CREATE INDEX IF NOT EXISTS company_domain_verifications_company_idx
    ON public.company_domain_verifications (company_id, created_at DESC);


DROP TRIGGER IF EXISTS company_domain_verifications_set_updated_at
    ON public.company_domain_verifications;
CREATE TRIGGER company_domain_verifications_set_updated_at
    BEFORE UPDATE ON public.company_domain_verifications
    FOR EACH ROW EXECUTE FUNCTION public.tg_set_updated_at();


-- -----------------------------------------------------------------------------
-- Same lockdown posture as every other table (see 0007)
-- -----------------------------------------------------------------------------
ALTER TABLE public.company_domain_verifications ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.company_domain_verifications FORCE  ROW LEVEL SECURITY;
-- No policies: deny by default.

REVOKE ALL ON public.company_domain_verifications FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.company_domain_verifications TO service_role;
-- DELETE granted, as on company_user_invites: a finished code is transient and
-- a retention sweep should be able to remove it. TRUNCATE withheld, per D-4.
REVOKE TRUNCATE ON public.company_domain_verifications FROM service_role;


COMMENT ON COLUMN public.companies.verification_path IS
    'Which question the registrant was asked: ''domain'' (prove control of a '
    'corporate mailbox) or ''documents'' (GST/CIN, read by a human). A routing '
    'record, not a judgement.';
COMMENT ON TABLE public.company_domain_verifications IS
    'Codes sent to a corporate address. Accepting one sets verified_domain, '
    'which proves somebody controls that mailbox - never that the company '
    'exists. Approval remains a human decision on both paths.';
