# Background sweeps

Six idempotent sweeps that expire stale state and satisfy the DPDP retention
and erasure obligations. Safe to run repeatedly - a second run in quick
succession is a no-op.

| # | Sweep | Acts on | Action |
|---|-------|---------|--------|
| 1 | `expire_consent_invitations` | `consent_pending` past `consent_expires_at` | -> `expired`, invalidate live tokens |
| 2 | `expire_lapsed_consents` | `consented` whose grant expired unused | -> `expired` |
| 3 | `expire_consent_tokens` | live tokens past `expires_at` | invalidate |
| 4 | `purge_consent_tokens` | tokens settled > `CONSENT_TOKEN_RETENTION_DAYS` | hard delete |
| 5 | `schedule_employee_retention` | employees whose transfers are all terminal | set `purge_after` |
| 6 | `purge_employee_references` | employees past `purge_after` | delete, or redact if referenced |

## Delete vs. redact (sweep 6)

`consents.employee_ref_id` is `ON DELETE RESTRICT` and `consents` is
append-only, so an employee whose consent record exists cannot be deleted - and
should not be. Destroying the evidence that consent was given would be a worse
compliance failure than retaining an anonymised row.

So: **delete when nothing references the row, redact when something does.**
Redaction overwrites `full_name`, `email`, `phone`, `phone_hash`, and
`employee_code`, leaving the consent record's foreign key and hash chain intact.
DPDP s.8(7) permits retention where compliance with law requires it.

Migration 0010 adds a CHECK constraint making a half-finished redaction a
constraint violation rather than a silent privacy failure.

## Running it

Two entry points, same code:

```bash
# CLI - all sweeps
python -m app.jobs.run_sweeps

# CLI - one named sweep, for investigating a specific problem
python -m app.jobs.run_sweeps purge_employee_references
```

Exit codes: `0` clean, `1` some rows failed (run completed), `2` config or
connection error (nothing ran).

```bash
# HTTP - for an external scheduler
curl -X POST https://your-api.onrender.com/api/v1/internal/sweeps/run \
  -H "X-Sweep-Token: $SWEEP_TRIGGER_TOKEN"
```

## Scheduling options on free tier

**Recommended: GitHub Actions** (`.github/workflows/sweeps.yml`). Free, reliable,
logged, and the request also wakes a sleeping Render free service. Set repository
secrets `DOCFLOW_API_URL` and `SWEEP_TRIGGER_TOKEN`.

**Render Cron Job** - the cleanest option, but Render cron is a paid feature. If
you upgrade, point it at `python -m app.jobs.run_sweeps` and drop the HTTP
trigger entirely.

**External cron service** (cron-job.org, EasyCron) - free tiers exist and can
POST with a header. Fine, but you are handing a third party a secret that
triggers privileged work; prefer GitHub Actions.

**Supabase `pg_cron`** - free on Supabase and runs inside the database, so it
survives the API being down. The cost is reimplementing this logic in SQL and
maintaining two copies of the rules. Worth revisiting only if API uptime becomes
the weak link.

**Not recommended: an in-process scheduler** (APScheduler in the FastAPI app).
Render's free web service sleeps after inactivity, so the scheduler stops firing
without any error - the worst failure mode, because it looks like nothing is
wrong.

## Safety properties

- **Bounded**: no sweep touches more than `SWEEP_BATCH_LIMIT` rows per run.
- **Never mutates evidence**: sweeps touch `transfers`, `consent_tokens`, and
  `employees_ref` only - never `consents` or `audit_log`.
- **Fail safe, not closed**: an unreadable timestamp leaves the row alone rather
  than acting on it. This is the opposite of the API's fail-closed reading, and
  deliberate: for a destructive batch job the safe direction is inaction.
- **Per-row isolation**: one bad row is counted, logged, and reported - it does
  not abort the sweep and is not silently skipped.
- **No PII in logs**: identifiers only.
