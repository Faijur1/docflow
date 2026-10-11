-- =============================================================================
-- 0025 - which branch an employee worked at
-- =============================================================================
-- WHY THIS COLUMN BELONGS ON employees_ref
--
-- employees_ref is keyed to source_company_id - the FORMER employer - and is
-- found-or-created per (source company, employee identity). So a branch
-- recorded here is a fact about the releasing company's own structure, stated
-- by the only party that knows it. That is also why the receiving company must
-- never be shown it: their view of another company's branches is exactly the
-- D-5 objection, and the request they typed could not have supplied it anyway.
--
-- WHAT IT IS FOR
--
-- Routing. A company with branches wants Mumbai's HR to see Mumbai's
-- departing employees and not Chennai's. The predicate goes in the query next
-- to the existing tenant filter, because a post-filter in Python can be
-- forgotten silently - which is what list_transfers already says about the
-- company filter.
--
-- NULLABLE, AND WHAT THAT MEANS
--
-- Null is "nobody has said yet", not "no branch". An untagged employee is
-- invisible to a branch-assigned member and visible to owners and admins, who
-- route it; tagging the record makes every later request for that person route
-- itself. Null is therefore the normal state of a new record and must stay
-- cheap to query.
--
-- THE BRANCH MUST BE THE SOURCE COMPANY'S OWN
--
-- A plain reference to company_locations would permit tagging an employee with
-- another company's branch - which would both misroute and leak. The composite
-- foreign key below makes that unrepresentable rather than merely discouraged.
-- =============================================================================


-- Prerequisite for the composite foreign key, which needs a unique constraint
-- on exactly the columns it references. Implied by the primary key on id, so
-- it can never actually be violated - it exists to be pointed at. (For the
-- same reason it is not mirrored in the test stub's index registry: a
-- duplicate would already have failed on the primary key.)
CREATE UNIQUE INDEX IF NOT EXISTS company_locations_company_id_id_key
    ON public.company_locations (company_id, id);


ALTER TABLE public.employees_ref
    ADD COLUMN IF NOT EXISTS location_id uuid;


DO $$ BEGIN
    ALTER TABLE public.employees_ref
        ADD CONSTRAINT employees_ref_location_in_source_company
            FOREIGN KEY (source_company_id, location_id)
            REFERENCES public.company_locations (company_id, id)
            -- A branch is archived, never deleted (see 0019), so this should
            -- not fire. RESTRICT rather than SET NULL so that if it ever does,
            -- it refuses instead of silently unrouting every employee at that
            -- branch.
            ON DELETE RESTRICT;
EXCEPTION WHEN duplicate_object THEN NULL; END $$;


-- The routing read: this company's employees at one branch. Partial, because
-- the untagged rows are found by their absence and never by this index.
CREATE INDEX IF NOT EXISTS employees_ref_location_idx
    ON public.employees_ref (source_company_id, location_id)
    WHERE location_id IS NOT NULL;

-- The admin's work queue: whose branch nobody has set yet.
CREATE INDEX IF NOT EXISTS employees_ref_untagged_idx
    ON public.employees_ref (source_company_id)
    WHERE location_id IS NULL;


COMMENT ON COLUMN public.employees_ref.location_id IS
    'Which of the SOURCE company''s branches this employee worked at, used to '
    'route their transfers. Null means not yet stated, which hides the '
    'transfer from branch-assigned members and leaves it to an admin. Never '
    'disclosed to the receiving company: it describes the other party''s '
    'internal structure.';
