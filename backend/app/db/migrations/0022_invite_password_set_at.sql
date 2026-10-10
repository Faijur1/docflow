-- =============================================================================
-- 0022 - record THAT a password was set, separately from the hash
-- =============================================================================
-- THE BUG THIS FIXES
--
-- 0020 asserted two things that cannot both hold of the same row:
--
--   company_user_invites_consumed_has_password
--       CHECK (consumed_at IS NULL OR password_hash IS NOT NULL)
--
-- and, in the service, on acceptance:
--
--       consumed_at = now(), password_hash = NULL, otp_hash = NULL
--
-- The intent of each was right. Consuming an invite means an account now
-- exists, which cannot have happened without a password being chosen - and
-- once the account exists, keeping the hash leaves a working credential on a
-- row nothing needs. Expressed as a constraint over the FINAL state, they are
-- a contradiction: the row is required to hold a password it is required to
-- have discarded.
--
-- Observed in a live test. The account was created, verified, and correct; the
-- invite update then failed on this constraint, leaving the invitation live
-- against an address that now had an account. A second attempt reported "an
-- account already exists for that email address", which is true, unhelpful,
-- and the opposite of what had happened from the user's point of view.
--
-- THE FIX
--
-- The invariant is about ORDER, not about what is still present. password_set_at
-- records that a password was chosen; the hash can then be discarded without
-- erasing the fact. Consumption is checked against the fact.
--
-- WHY NOT JUST DROP THE CONSTRAINT
--
-- Because the thing it was reaching for is real: an invite marked consumed
-- without a password ever having been set would mean an account was created
-- from a link alone, which is the whole property the two-step flow exists to
-- prevent. Dropping the check would make that unobservable.
-- =============================================================================


ALTER TABLE public.company_user_invites
    ADD COLUMN IF NOT EXISTS password_set_at timestamptz;


-- Any row that currently holds a hash had one set; any row already consumed
-- must have had one, or it could not have been consumed under the old rule.
UPDATE public.company_user_invites
   SET password_set_at = COALESCE(updated_at, created_at)
 WHERE password_set_at IS NULL
   AND (password_hash IS NOT NULL OR consumed_at IS NOT NULL);


ALTER TABLE public.company_user_invites
    DROP CONSTRAINT IF EXISTS company_user_invites_consumed_has_password;

DO $$ BEGIN
    ALTER TABLE public.company_user_invites
        -- An invite cannot be consumed unless a password was chosen first.
        -- Checked against the fact rather than the hash, so acceptance is free
        -- to discard the credential it no longer needs.
        ADD CONSTRAINT company_user_invites_consumed_after_password
            CHECK (consumed_at IS NULL OR password_set_at IS NOT NULL);
EXCEPTION WHEN duplicate_object THEN NULL; END $$;


-- The same correction to the OTP rule, for the same reason: a code may only be
-- issued after a password is chosen, and that stays true once the hash is gone.
ALTER TABLE public.company_user_invites
    DROP CONSTRAINT IF EXISTS company_user_invites_otp_follows_password;

DO $$ BEGIN
    ALTER TABLE public.company_user_invites
        ADD CONSTRAINT company_user_invites_otp_after_password
            CHECK (otp_hash IS NULL OR password_set_at IS NOT NULL);
EXCEPTION WHEN duplicate_object THEN NULL; END $$;


COMMENT ON COLUMN public.company_user_invites.password_set_at IS
    'When the invitee chose a password. Outlives password_hash, which is '
    'discarded once the account exists - so "was a password set?" stays '
    'answerable without keeping the credential.';
