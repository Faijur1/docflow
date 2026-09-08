# Database layer

Supabase (managed PostgreSQL). Row Level Security is enabled and FORCED on
every table, with **zero policies** - see `migrations/0007_rls_lockdown.sql` for
the reasoning. Only `service_role` reaches the data, and that key lives only in
the backend environment.

## Applying migrations

Run the files in `migrations/` in filename order, via the Supabase SQL editor or
the CLI:

```bash
supabase db execute --file app/db/migrations/0001_extensions_and_types.sql
# ... through 0007
```

## After applying, always check the posture

```sql
SELECT * FROM public.v_rls_posture ORDER BY table_name;
```

Every row must read `rls_enabled = true`, `rls_forced = true`, `policy_count = 0`.
Anything else is a security regression.

## Verifying the tamper-evident chains

Run periodically, and before producing consent evidence for a regulator. Both
must return zero rows:

```sql
SELECT * FROM public.verify_consent_chain();
SELECT * FROM public.verify_audit_chain();
```

## Regression suite

`verify_schema.sql` exercises the lifecycle guard, consent scope enforcement,
immutability triggers, hash chains, tamper detection, and role isolation. Run it
against a throwaway PostgreSQL 16 instance, never against real data:

```bash
docker run -d --name pgtest -e POSTGRES_PASSWORD=test -p 55432:5432 postgres:16-alpine
docker exec -i pgtest psql -U postgres -c \
  "CREATE ROLE anon NOLOGIN; CREATE ROLE authenticated NOLOGIN; CREATE ROLE service_role NOLOGIN BYPASSRLS;"
for f in app/db/migrations/*.sql; do docker exec -i pgtest psql -U postgres -v ON_ERROR_STOP=1 -q < "$f"; done
docker exec -i pgtest psql -U postgres -q < app/db/verify_schema.sql
docker rm -f pgtest
```

## Migrations 0008-0011 - not yet applied

`0008_consent_tokens.sql`, `0009_transfer_documents.sql`,
`0010_retention_and_expiry.sql`, and `0011_audit_verification.sql` have NOT been
run against a real PostgreSQL instance. Migrations 0001-0007 were verified against PostgreSQL 16; these three
were written afterwards and have only been reviewed by hand.

0010 needs particular care because it does two things beyond adding a column:
it REPLACES the status-transition trigger function from 0004 (adding the
`consented -> expired` edge), and it drops and recreates
`employees_ref_email_hash_idx` as a partial index. Apply to a Supabase branch or
staging project first, then re-run the posture check below and
`verify_schema.sql` before trusting it.

0011 adds `verify_consent_record()` and `chain_summary()`, both called over
PostgREST RPC. Confirm they are callable as `service_role` after applying, since
PostgreSQL grants EXECUTE to PUBLIC by default and 0011 revokes that.

## Rules

- Never use the service-role key to serve a user request without an explicit
  tenant check in application code - it bypasses RLS entirely.
- Never add an RLS policy without a written threat-model review. The absence of
  policies is the control.
- `consents` and `audit_log` are append-only. Do not add UPDATE/DELETE grants.
