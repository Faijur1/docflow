-- =============================================================================
-- 0024 - who inside a company is handling a transfer
-- =============================================================================
-- THE PROBLEM
--
-- A company's transfers arrive in one shared pile. With one HR user that is
-- fine; with a branch network it means two people work the same request and
-- neither knows, or everybody assumes somebody else has it.
--
-- WHY NOT COLUMNS ON transfers
--
-- Two reasons, and both matter.
--
--   transfers.status is a state machine shared by BOTH companies, guarded by
--   tg_transfers_guard_status and the immutability triggers. Claiming is one
--   company's internal work assignment, not a stage of the transfer. Putting
--   it on transfers means an internal queue action mutates trigger-guarded
--   state that the counterparty also reads.
--
--   Both parties have work to do. The releasing company uploads; the receiving
--   company collects. A single claimed_by column cannot express two queues,
--   and two sets of columns is one table doing two jobs badly.
--
-- So: one row per (transfer, company), and company_id is WHOSE QUEUE. Each
-- side claims independently and neither sees the other's assignment.
--
-- THE PARTIAL UNIQUE INDEX IS THE CONCURRENCY CONTROL
--
-- Two people clicking at the same moment is the normal case, not the edge
-- case. The second insert violates transfer_assignments_one_live_claim and the
-- API turns that into "already claimed by ..." - rather than two rows, two
-- people, and duplicated work. Nothing is serialised in application code,
-- because application code cannot see the other request.
--
-- A CLAIM NAMES A PERSON
--
-- claimed_by is NOT NULL. An API key authenticates a machine and has no user
-- id, so a key cannot claim: there would be nobody to name. This is the same
-- rule audit_log_actor_identified applies to the audit trail - an identity
-- that is allowed to be absent is a record that is allowed to be a lie.
--
-- RELEASED ROWS ARE KEPT
--
-- A release is not an undo. Who held a request, for how long, and who took it
-- off them is exactly what gets asked after something goes wrong, so rows are
-- retained and the live queue reads WHERE released_at IS NULL.
-- =============================================================================


-- -----------------------------------------------------------------------------
-- Prerequisite: let a composite foreign key point at (company, user)
-- -----------------------------------------------------------------------------
-- company_users already has a primary key on id alone. A foreign key needs a
-- unique constraint on exactly the columns it references, so a plain
-- (company_id, id) index is added to carry the one below.
CREATE UNIQUE INDEX IF NOT EXISTS company_users_company_id_id_key
    ON public.company_users (company_id, id);


CREATE TABLE IF NOT EXISTS public.transfer_assignments (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    -- RESTRICT on both, matching audit_log after D-1: an assignment is part of
    -- the record of who did what, and deleting a transfer or a company out
    -- from under it would quietly erase that.
    transfer_id     uuid NOT NULL
                    REFERENCES public.transfers (id) ON DELETE RESTRICT,
    -- WHOSE QUEUE. Always the authenticated company, never a value a caller
    -- supplies - the same discipline that makes the authenticated company
    -- always to_company_id when a transfer is created.
    company_id      uuid NOT NULL
                    REFERENCES public.companies (id) ON DELETE RESTRICT,

    -- Who is doing the work. NOT NULL: see "a claim names a person" above.
    claimed_by      uuid NOT NULL,
    claimed_at      timestamptz NOT NULL DEFAULT now(),

    released_at     timestamptz,
    -- Who released it. Distinguishes "I handed it back" from "an admin took it
    -- off me", which is the question asked in a dispute and is awkward to
    -- reconstruct from the audit log alone.
    released_by     uuid,
    release_reason  text,

    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),

    -- The claimant must belong to the company whose queue this is. A service
    -- check would also catch this, but only until some future code path
    -- forgets; this cannot be forgotten.
    CONSTRAINT transfer_assignments_claimant_in_company
        FOREIGN KEY (company_id, claimed_by)
        REFERENCES public.company_users (company_id, id) ON DELETE RESTRICT,
    -- Likewise for whoever released it, when that is recorded.
    CONSTRAINT transfer_assignments_releaser_in_company
        FOREIGN KEY (company_id, released_by)
        REFERENCES public.company_users (company_id, id) ON DELETE RESTRICT,

    -- A release cannot predate the claim it ends.
    CONSTRAINT transfer_assignments_released_after_claim
        CHECK (released_at IS NULL OR released_at >= claimed_at),
    -- released_by only means something on a released row.
    CONSTRAINT transfer_assignments_releaser_only_when_released
        CHECK (released_at IS NOT NULL OR released_by IS NULL),
    CONSTRAINT transfer_assignments_reason_only_when_released
        CHECK (released_at IS NOT NULL OR release_reason IS NULL),
    CONSTRAINT transfer_assignments_reason_len
        CHECK (release_reason IS NULL OR char_length(release_reason) <= 200)
);


-- At most one live claim per (transfer, company). This is the control that
-- makes two simultaneous claims safe; see the header.
CREATE UNIQUE INDEX IF NOT EXISTS transfer_assignments_one_live_claim
    ON public.transfer_assignments (transfer_id, company_id)
    WHERE released_at IS NULL;

-- The queue read: one company's live claims, newest first.
CREATE INDEX IF NOT EXISTS transfer_assignments_queue_idx
    ON public.transfer_assignments (company_id, claimed_at DESC)
    WHERE released_at IS NULL;

-- "What is this person holding", for the admin who has to reassign it.
CREATE INDEX IF NOT EXISTS transfer_assignments_claimant_idx
    ON public.transfer_assignments (claimed_by)
    WHERE released_at IS NULL;

-- Every assignment a transfer has ever had, for reconstructing history.
CREATE INDEX IF NOT EXISTS transfer_assignments_transfer_idx
    ON public.transfer_assignments (transfer_id, claimed_at DESC);


DROP TRIGGER IF EXISTS transfer_assignments_set_updated_at
    ON public.transfer_assignments;
CREATE TRIGGER transfer_assignments_set_updated_at
    BEFORE UPDATE ON public.transfer_assignments
    FOR EACH ROW EXECUTE FUNCTION public.tg_set_updated_at();


-- -----------------------------------------------------------------------------
-- Same lockdown posture as every other table (see 0007)
-- -----------------------------------------------------------------------------
ALTER TABLE public.transfer_assignments ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.transfer_assignments FORCE  ROW LEVEL SECURITY;
-- No policies: deny by default.

REVOKE ALL ON public.transfer_assignments FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON public.transfer_assignments TO service_role;
-- No DELETE and no TRUNCATE. Unlike an invite or a verification code, an
-- assignment is a record of who handled someone's employment documents.
-- Releasing is an UPDATE; there is no legitimate reason to erase the row.
REVOKE DELETE, TRUNCATE ON public.transfer_assignments FROM service_role;


COMMENT ON TABLE public.transfer_assignments IS
    'Which person inside a company is handling a transfer. One row per '
    '(transfer, company) claim, so both parties queue independently and '
    'neither sees the other''s assignment. Released rows are kept.';
COMMENT ON COLUMN public.transfer_assignments.company_id IS
    'Whose queue this claim belongs to - always the authenticated company, '
    'never caller-supplied.';
COMMENT ON COLUMN public.transfer_assignments.claimed_by IS
    'The person doing the work. NOT NULL, so an API key cannot claim: there '
    'would be nobody to name.';
COMMENT ON COLUMN public.transfer_assignments.released_by IS
    'Who ended the claim, distinguishing a hand-back from an admin takeover.';
