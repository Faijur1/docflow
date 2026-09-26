-- =============================================================================
-- 0021 - which branch a person belongs to
-- =============================================================================
-- Half of the routing match. The other half is employees_ref.location_id, added
-- when routing itself is built; this one is needed earlier because an invitation
-- assigns the branch, and the account is created from the invitation.
--
-- NULLABLE, AND THAT IS NOT A GAP
--
-- A company with no branches configured has nobody to assign, and must keep
-- working exactly as it does today - everyone sees everything. Requiring a
-- branch would make routing a prerequisite for using the product.
--
-- What null must never come to mean is "all branches". That would make an
-- unassigned account quietly more powerful than an assigned one, and the way
-- to get it would be to leave a field blank. Where routing applies, null means
-- the person sees the unassigned queue, not everything.
-- =============================================================================


ALTER TABLE public.company_users
    ADD COLUMN IF NOT EXISTS location_id uuid
        REFERENCES public.company_locations (id) ON DELETE RESTRICT;


-- The routing query: who is at this branch.
CREATE INDEX IF NOT EXISTS company_users_location_idx
    ON public.company_users (location_id)
    WHERE location_id IS NOT NULL AND disabled_at IS NULL;


COMMENT ON COLUMN public.company_users.location_id IS
    'The branch this person is scoped to. Null where the company has no '
    'branches, or the person is not scoped to one. Never means "all branches": '
    'an unassigned account must not outrank an assigned one.';
