-- =============================================================================
-- 0013 - password_reset_tokens, and session invalidation support
-- =============================================================================
-- Before this, the only way to reset a password was writing to the database by
-- hand. That is workable for one operator on a staging box and unacceptable in
-- production.
--
-- TOKEN DESIGN, MIRRORING consent_tokens
--   * 256 bits of entropy, stored only as a SHA-256 digest. A plain hash is the
--     right choice: the input cannot be brute-forced, so a slow KDF would add
--     latency and nothing else.
--   * Single use, enforced by a compare-and-set on consumed_at.
--   * Short lived, because a reset link is a full account takeover in an inbox.
--
-- WHY TWO NULLABLE FOREIGN KEYS RATHER THAN ONE POLYMORPHIC COLUMN
-- A token belongs to a company user or a platform admin. A single subject_id
-- with a "kind" column cannot be a foreign key to either table, so nothing
-- would stop a token pointing at a row that no longer exists. Two nullable
-- references with a CHECK that exactly one is set keeps referential integrity
-- and lets a deleted account take its tokens with it.
-- =============================================================================

CREATE TABLE IF NOT EXISTS public.password_reset_tokens (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    -- Exactly one of these is set; see the constraint below.
    company_user_id     uuid REFERENCES public.company_users (id) ON DELETE CASCADE,
    platform_admin_id   uuid REFERENCES public.platform_admins (id) ON DELETE CASCADE,

    -- SHA-256 hex of the token that was emailed. The plaintext is never stored,
    -- so a database compromise does not yield working reset links.
    token_hash          text NOT NULL,

    expires_at          timestamptz NOT NULL,
    -- Set the moment the token is spent. One-way and atomic, so a replayed
    -- request cannot reset a password twice.
    consumed_at         timestamptz,
    -- Set when superseded by a newer request, or killed for another reason.
    invalidated_at      timestamptz,
    invalidation_reason text,

    -- Context of the request, retained briefly for abuse investigation. Not
    -- shown to anyone and removed with the row.
    requested_ip        inet,
    requested_user_agent text,

    created_at          timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT prt_token_hash_format
        CHECK (token_hash ~ '^[a-f0-9]{64}$'),
    -- Exactly one subject. Neither zero nor both.
    CONSTRAINT prt_exactly_one_subject
        CHECK (num_nonnulls(company_user_id, platform_admin_id) = 1),
    CONSTRAINT prt_expiry_after_creation
        CHECK (expires_at > created_at),
    -- A token cannot be both spent and killed.
    CONSTRAINT prt_terminal_state_exclusive
        CHECK (consumed_at IS NULL OR invalidated_at IS NULL),
    CONSTRAINT prt_user_agent_len
        CHECK (requested_user_agent IS NULL
               OR char_length(requested_user_agent) <= 512),
    CONSTRAINT prt_invalidation_reason_len
        CHECK (invalidation_reason IS NULL
               OR char_length(invalidation_reason) <= 200)
);

CREATE UNIQUE INDEX IF NOT EXISTS prt_token_hash_key
    ON public.password_reset_tokens (token_hash);

-- At most one live token per account. Requesting a new link must invalidate the
-- old one, and this enforces that rather than trusting it.
CREATE UNIQUE INDEX IF NOT EXISTS prt_one_live_per_company_user
    ON public.password_reset_tokens (company_user_id)
    WHERE company_user_id IS NOT NULL
      AND consumed_at IS NULL AND invalidated_at IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS prt_one_live_per_admin
    ON public.password_reset_tokens (platform_admin_id)
    WHERE platform_admin_id IS NOT NULL
      AND consumed_at IS NULL AND invalidated_at IS NULL;

-- Drives the expiry sweep.
CREATE INDEX IF NOT EXISTS prt_expiry_idx
    ON public.password_reset_tokens (expires_at)
    WHERE consumed_at IS NULL AND invalidated_at IS NULL;

-- Settled tokens the purge sweep may delete.
CREATE INDEX IF NOT EXISTS prt_settled_idx
    ON public.password_reset_tokens (created_at)
    WHERE consumed_at IS NOT NULL OR invalidated_at IS NOT NULL;


-- A consumed token is settled history: it must not be revived or re-pointed.
CREATE OR REPLACE FUNCTION public.tg_password_reset_tokens_guard()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $fn$
BEGIN
    IF NEW.token_hash IS DISTINCT FROM OLD.token_hash
    OR NEW.company_user_id IS DISTINCT FROM OLD.company_user_id
    OR NEW.platform_admin_id IS DISTINCT FROM OLD.platform_admin_id THEN
        RAISE EXCEPTION 'Reset token % is immutable in its identity', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;

    IF OLD.consumed_at IS NOT NULL
       AND NEW.consumed_at IS DISTINCT FROM OLD.consumed_at THEN
        RAISE EXCEPTION 'Reset token % is already used', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;

    RETURN NEW;
END;
$fn$;

DROP TRIGGER IF EXISTS password_reset_tokens_guard ON public.password_reset_tokens;
CREATE TRIGGER password_reset_tokens_guard
    BEFORE UPDATE ON public.password_reset_tokens
    FOR EACH ROW EXECUTE FUNCTION public.tg_password_reset_tokens_guard();


-- -----------------------------------------------------------------------------
-- Session invalidation
-- -----------------------------------------------------------------------------
-- Sessions are signed tokens, not database rows, so there is nothing to delete
-- when a password changes. Instead each account carries a cutoff: any session
-- issued before it is refused.
--
-- Be precise about what this gives you. Revocation takes effect on the holder's
-- NEXT request, not instantly - which is the honest ceiling for a stateless
-- design, and acceptable here because every request already re-reads the
-- account row. If instantaneous revocation is ever required, this becomes a
-- sessions table and the column stops being needed.

ALTER TABLE public.company_users
    ADD COLUMN IF NOT EXISTS sessions_valid_from timestamptz;
ALTER TABLE public.platform_admins
    ADD COLUMN IF NOT EXISTS sessions_valid_from timestamptz;

COMMENT ON COLUMN public.company_users.sessions_valid_from IS
    'Sessions issued before this moment are refused. Set on password reset.';
COMMENT ON COLUMN public.platform_admins.sessions_valid_from IS
    'Sessions issued before this moment are refused. Set on password reset.';


-- -----------------------------------------------------------------------------
-- Same lockdown posture as every other table (see 0007)
-- -----------------------------------------------------------------------------
ALTER TABLE public.password_reset_tokens ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.password_reset_tokens FORCE  ROW LEVEL SECURITY;
-- No policies: deny by default, service-role only.

REVOKE ALL ON public.password_reset_tokens FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.password_reset_tokens TO service_role;

COMMENT ON TABLE public.password_reset_tokens IS
    'Single-use, short-lived password reset tokens. Stored only as SHA-256.';
