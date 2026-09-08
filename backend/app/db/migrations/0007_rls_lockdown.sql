-- =============================================================================
-- 0007 - Row Level Security lockdown
-- =============================================================================
-- THREAT MODEL
--
-- Supabase exposes PostgREST directly to the internet. Anyone holding the anon
-- key - which ships in every browser bundle - can issue queries as the `anon`
-- role, and any signed-in end user can query as `authenticated`. The default
-- posture of a Supabase project is therefore "the internet can talk to your
-- database", and RLS is the only thing standing in the way.
--
-- POSTURE CHOSEN: total deny-by-default, service-role-only.
--
-- We enable RLS on every table and deliberately create ZERO policies. In
-- PostgreSQL, a table with RLS enabled and no applicable policy yields no rows
-- on SELECT and rejects every INSERT/UPDATE/DELETE. There is no policy to find
-- a hole in, because there is no policy.
--
-- Only `service_role` reaches the data. That role carries the BYPASSRLS
-- attribute, so it is unaffected by the above, and its key lives exclusively in
-- the FastAPI backend's environment - never in the frontend. Tenant isolation
-- is therefore enforced in application code, on a database that refuses to talk
-- to anyone else. This is the standard posture for a B2B multi-tenant system
-- where the tenant boundary is a company, not a Supabase auth user.
--
-- Why not per-tenant RLS policies instead? Because our callers are companies
-- authenticating with API keys and HR-system integrations, not Supabase auth
-- users. There is no trustworthy auth.uid() to write a policy against, and a
-- policy driven by a client-supplied claim would be security theatre.
--
-- DEFENCE IN DEPTH: we also REVOKE every privilege from anon/authenticated. If
-- a future migration accidentally adds a permissive policy, the missing table
-- grant still blocks access. Two independent controls must fail, not one.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. Enable (and FORCE) RLS on every table
-- -----------------------------------------------------------------------------
-- FORCE additionally subjects the table owner to RLS. Supabase's `postgres`
-- role holds BYPASSRLS so migrations still work, but if ownership ever moves to
-- a role without that attribute, the tables stay protected rather than opening
-- up silently.

ALTER TABLE public.companies        ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.companies        FORCE  ROW LEVEL SECURITY;

ALTER TABLE public.company_api_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.company_api_keys FORCE  ROW LEVEL SECURITY;

ALTER TABLE public.employees_ref    ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.employees_ref    FORCE  ROW LEVEL SECURITY;

ALTER TABLE public.transfers        ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.transfers        FORCE  ROW LEVEL SECURITY;

ALTER TABLE public.consents         ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.consents         FORCE  ROW LEVEL SECURITY;

ALTER TABLE public.audit_log        ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.audit_log        FORCE  ROW LEVEL SECURITY;

-- NOTE: no CREATE POLICY statements anywhere in this file. That absence is the
-- security control. Do not add a policy without a written threat-model review.


-- -----------------------------------------------------------------------------
-- 2. Remove all table and function privileges from public-facing roles
-- -----------------------------------------------------------------------------

REVOKE ALL ON ALL TABLES    IN SCHEMA public FROM anon, authenticated;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM anon, authenticated;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM anon, authenticated;
REVOKE ALL ON SCHEMA public                  FROM anon, authenticated;

-- Same treatment for anything created by future migrations, so a new table is
-- locked down the moment it exists rather than when someone remembers.
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    REVOKE ALL ON TABLES    FROM anon, authenticated;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    REVOKE ALL ON SEQUENCES FROM anon, authenticated;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    REVOKE ALL ON FUNCTIONS FROM anon, authenticated;

-- PostgreSQL grants EXECUTE on new functions to PUBLIC by default. Our helpers
-- read consent and audit data, so that default is unacceptable.
REVOKE ALL ON FUNCTION public.has_active_consent(uuid)        FROM PUBLIC;
REVOKE ALL ON FUNCTION public.verify_consent_chain()          FROM PUBLIC;
REVOKE ALL ON FUNCTION public.verify_audit_chain()            FROM PUBLIC;
REVOKE ALL ON FUNCTION public.sha256_hex(text)                FROM PUBLIC;
REVOKE ALL ON FUNCTION public.consent_canonical_payload(public.consents) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.audit_canonical_payload(public.audit_log)  FROM PUBLIC;

GRANT EXECUTE ON FUNCTION public.has_active_consent(uuid)     TO service_role;
GRANT EXECUTE ON FUNCTION public.verify_consent_chain()       TO service_role;
GRANT EXECUTE ON FUNCTION public.verify_audit_chain()         TO service_role;


-- -----------------------------------------------------------------------------
-- 3. Grant the backend exactly what it needs, and nothing more
-- -----------------------------------------------------------------------------

GRANT USAGE ON SCHEMA public TO service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON
    public.companies,
    public.company_api_keys,
    public.employees_ref,
    public.transfers
TO service_role;

-- Append-only tables: the backend may write and read, never modify or remove.
-- The triggers already refuse mutation; withholding the privilege means the
-- attempt never reaches the trigger. Two independent barriers again.
GRANT SELECT, INSERT ON public.consents  TO service_role;
GRANT SELECT, INSERT ON public.audit_log TO service_role;

GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO service_role;


-- -----------------------------------------------------------------------------
-- 4. Verification
-- -----------------------------------------------------------------------------
-- Run this after applying migrations. Every row must report rls_enabled = true,
-- rls_forced = true, and policy_count = 0.

CREATE OR REPLACE VIEW public.v_rls_posture AS
SELECT
    c.relname::text AS table_name,
    c.relrowsecurity   AS rls_enabled,
    c.relforcerowsecurity AS rls_forced,
    (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) AS policy_count
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public'
  AND c.relkind = 'r';

REVOKE ALL ON public.v_rls_posture FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.v_rls_posture TO service_role;

COMMENT ON VIEW public.v_rls_posture IS
    'Self-check: every table must show rls_enabled, rls_forced, and 0 policies.';
