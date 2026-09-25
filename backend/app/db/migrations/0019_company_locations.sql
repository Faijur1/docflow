-- =============================================================================
-- 0019 - company_locations
-- =============================================================================
-- WHAT THIS TABLE IS
--
-- A company's branches, as rows rather than as free text on the things that
-- reference them.
--
-- WHY A TABLE AND NOT A COLUMN ON EACH SIDE
--
-- Location routing works by matching an HR's branch to an employee's branch. If
-- both sides held free text, that match would be a string comparison, and the
-- comparison fails on "Mumbai" against "mumbai" against "Mumbai ". The failure
-- is silent: nothing routes, no error is raised, and the request lands in the
-- unassigned queue with no indication that a typo put it there.
--
-- A foreign key makes the mismatch impossible to express. Two references either
-- point at the same row or they do not.
--
-- ARCHIVED, NOT DELETED
--
-- company_users and employees_ref will both reference these, and those
-- references outlive the branch. A closed office still explains where an
-- employee worked and which HR handled their transfer, so a branch is retired
-- from the pickers rather than removed from the record.
--
-- OPTIONAL FOR THE COMPANY
--
-- Nothing requires a company to have locations. One with none behaves exactly
-- as it does today: every user sees everything. Routing must never be a
-- prerequisite for using the product, and most companies have one office.
-- =============================================================================


CREATE TABLE IF NOT EXISTS public.company_locations (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    -- RESTRICT, as everywhere else: this is part of the record of how a
    -- transfer was handled, and it outlives tidiness (see 0016).
    company_id      uuid NOT NULL
                    REFERENCES public.companies (id) ON DELETE RESTRICT,

    -- What people call the branch. Shown in pickers and on the queue.
    name            text NOT NULL,
    -- Optional short form, for companies that already have branch codes and
    -- would rather see "BOM-1" than "Mumbai, Andheri East".
    code            text,

    -- Set to retire a branch. Existing references keep resolving.
    archived_at     timestamptz,

    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT company_locations_name_len
        CHECK (char_length(name) BETWEEN 1 AND 120),
    -- Whitespace-only names would pass a length check and render as blank
    -- rows that cannot be told apart.
    CONSTRAINT company_locations_name_not_blank
        CHECK (btrim(name) <> ''),
    CONSTRAINT company_locations_code_len
        CHECK (code IS NULL OR char_length(btrim(code)) BETWEEN 1 AND 32)
);


-- One name per company, case-insensitively. This is the constraint that makes
-- the routing match trustworthy: "Mumbai" and "mumbai" cannot both exist, so a
-- user and an employee cannot be assigned to two branches that look identical.
--
-- Not filtered on archived_at: reusing the name of a retired branch would make
-- the audit trail ambiguous about which one a past transfer meant.
CREATE UNIQUE INDEX IF NOT EXISTS company_locations_unique_name
    ON public.company_locations (company_id, lower(name));

CREATE UNIQUE INDEX IF NOT EXISTS company_locations_unique_code
    ON public.company_locations (company_id, lower(code))
    WHERE code IS NOT NULL;

-- The picker query: this company's live branches.
CREATE INDEX IF NOT EXISTS company_locations_live_idx
    ON public.company_locations (company_id)
    WHERE archived_at IS NULL;


DROP TRIGGER IF EXISTS company_locations_set_updated_at ON public.company_locations;
CREATE TRIGGER company_locations_set_updated_at
    BEFORE UPDATE ON public.company_locations
    FOR EACH ROW EXECUTE FUNCTION public.tg_set_updated_at();


-- -----------------------------------------------------------------------------
-- Same lockdown posture as every other table (see 0007)
-- -----------------------------------------------------------------------------
ALTER TABLE public.company_locations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.company_locations FORCE  ROW LEVEL SECURITY;
-- No policies: deny by default.

REVOKE ALL ON public.company_locations FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON public.company_locations TO service_role;

-- And take back what Supabase grants by default, per D-4: a bare GRANT of three
-- privileges does not restrict the role to three. Branches are archived, never
-- deleted, so the capability should not be lying around.
REVOKE DELETE, TRUNCATE ON public.company_locations FROM service_role;


COMMENT ON TABLE public.company_locations IS
    'A company''s branches. Referenced by company_users and employees_ref so '
    'that routing is a foreign key match rather than a string comparison.';
COMMENT ON COLUMN public.company_locations.archived_at IS
    'Retired from pickers. Never deleted: existing references describe how a '
    'past transfer was handled and must keep resolving.';
