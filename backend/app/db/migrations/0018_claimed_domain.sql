-- =============================================================================
-- 0018 - separate the domain a company CLAIMS from one that has been verified
-- =============================================================================
-- WHAT WAS WRONG
--
-- companies.verified_domain was accepted as a field on the registration
-- payload. It was validated for shape - lowercased, "www." stripped, checked
-- against a domain pattern - and nothing whatsoever proved the registrant
-- controlled it.
--
-- So the column asserted a property the system never established. That is the
-- same defect as D-1 (ON DELETE SET NULL that could never fire) and D-4 (GRANTs
-- that restricted nothing): a name describing an intention rather than a state.
--
-- It is not theoretical here. Every company in the development database that
-- had this column set registered from a free-provider contact address while
-- asserting a corporate domain, and most were then approved. The directory can
-- be searched by domain, so an unproven claim is exactly the material for a
-- lookalike company to be found and addressed by a counterparty who believes
-- the domain means something.
--
-- WHAT THIS DOES
--
--   claimed_domain      what the registrant's own email address is on.
--                       Derived from that address by the application, never
--                       accepted as a separate field - taking it separately is
--                       what allowed the claim and the mailbox to disagree.
--
--   verified_domain     written ONLY once control has actually been
--                       established. The name becomes true.
--
--   domain_verified_at  when, and therefore whether.
--
-- EXISTING ROWS
--
-- Every current value moves to claimed_domain, because that is what it always
-- was, and verified_domain is cleared. This is not data loss: no process ever
-- verified any of these, so an empty column is the accurate state rather than a
-- regression. Until the verification flow exists, a directory lookup by domain
-- finds nothing - which is strictly safer than returning matches for domains
-- nobody proved.
-- =============================================================================


ALTER TABLE public.companies
    ADD COLUMN IF NOT EXISTS claimed_domain text;

ALTER TABLE public.companies
    ADD COLUMN IF NOT EXISTS domain_verified_at timestamptz;


-- Move the claim to the column that describes it, then clear the one that
-- overstated it. Guarded so re-running the migration cannot wipe domains that
-- have since been genuinely verified.
UPDATE public.companies
   SET claimed_domain = verified_domain
 WHERE verified_domain IS NOT NULL
   AND claimed_domain IS NULL
   AND domain_verified_at IS NULL;

UPDATE public.companies
   SET verified_domain = NULL
 WHERE domain_verified_at IS NULL;


DO $$ BEGIN
    ALTER TABLE public.companies
        -- Same shape rule the application applies, so a value that bypassed
        -- the API cannot be stored in a form the directory would never match.
        ADD CONSTRAINT companies_claimed_domain_format
            CHECK (claimed_domain IS NULL
                   OR claimed_domain ~ '^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    ALTER TABLE public.companies
        -- A verified domain must say when it was verified, and a verification
        -- timestamp must say what it verified. Either alone is a half-written
        -- record that later reads as fact.
        ADD CONSTRAINT companies_domain_verification_complete
            CHECK ((verified_domain IS NULL) = (domain_verified_at IS NULL));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;


COMMENT ON COLUMN public.companies.claimed_domain IS
    'The domain of the registrant''s own email address, derived by the '
    'application. A claim, not evidence: it says where they could receive '
    'mail at sign-up, nothing more.';

COMMENT ON COLUMN public.companies.verified_domain IS
    'Set only when control of the domain has been established. Never written '
    'from registration input. Null means unproven, not unknown.';

COMMENT ON COLUMN public.companies.domain_verified_at IS
    'When control was established, and by extension whether. Paired with '
    'verified_domain by CHECK: neither may be set without the other.';
