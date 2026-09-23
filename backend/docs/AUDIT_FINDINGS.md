# Security audit findings

Findings from the full-project audit, with what has been done about each. Open
items are the ones that still need a decision or a change.

Severity is about consequence if exploited, not about effort to fix.

---

## Open

Nothing from the audit itself is outstanding. What remains is blocked on
decisions or infrastructure rather than on code, and is recorded here so an
empty findings list is not mistaken for a finished system.

| Item | Status | Blocked on |
|------|--------|-----------|
| **Malware scanning** | Accepted risk for the closed pilot, disclosed in writing | A paid tier (ClamAV needs ~1–1.3 GB against a 512 MB instance) or a third-party processor. See `DESIGN_malware_scanning.md` and `PILOT_DISCLOSURE.md` |
| **Notice v3.0.0** | Drafted, registered, deliberately not current | Must not go current until scanning actually runs; a test pins this |
| **Sender domain verification** | Deferred | A domain, and the product name being final. Consent email currently delivers only to the provider account owner, so no real employee can be reached |
| **`CONSENT_PORTAL_URL` / `PASSWORD_RESET_URL`** | Guarded in production | A deployed frontend. Verification alone moves this from "nobody receives the email" to "everybody receives one they cannot act on" |
| **`COOKIE_DOMAIN`** | Documented, deliberately unguarded | A deployment topology. See below |
| **Component rendering tests** | Not written | Nothing — `UploadControl` and `CollectControl` need jsdom and a React plugin. The security-relevant logic is covered; this is presentation |
| **D-5: a manifest cannot rename a known employee** | Correct and deliberate; operators will not expect it | Nothing — documented, see below |
| **D-4: `service_role` holds DELETE/TRUNCATE everywhere** | Comments claim otherwise; trigger protects `audit_log` | Nothing — see below |
| **`deactivated` company path has no UI** | Works, unreachable from the console | Nothing. Retiring a company currently needs a script calling `AdminService`. A capability that exists and cannot be reached is how D-3 began |

### D-5 — a manifest cannot rename an employee the former employer already knows (low)

**Correct behaviour with a surprising consequence. Documented rather than
changed.**

`find_or_create_employee_ref` matches on a blind index of the email address
within the former employer's namespace, and returns the existing record when
one is found. It never reports whether it found or created — because a function
that did would let any verified company probe whether a given person worked
somewhere, which is the exact disclosure this platform exists to control.

The consequence in bulk: if an employee reference already exists for that
address under that former employer, **the name in the manifest is ignored**.
Observed in the first live batch: a row carrying one name attached to an
existing reference stored under a different one, because that address had
been used in earlier testing under the same company. The manifest's name was
silently discarded.

**Why this is not a bug.** The alternative is updating the stored name from
whatever a manifest says, which would let the receiving company overwrite the
former employer's own record of its former employee, by asserting a name. The
employee reference belongs to the source company's namespace, and a counterparty
should not be able to edit it.

**Why it still needs writing down.** An operator uploading fifty rows will
reasonably assume the names they typed are the names on file. They are not,
for anyone already known. Nothing tells them, and the platform deliberately
cannot, because saying "this person already existed" is the oracle.

**If it is ever addressed**, the shape would be a reconciliation the SOURCE
company performs on its own employees - not something the receiving company's
manifest does implicitly. Any change here has to keep the find-or-create path
silent about which of the two it did.

Found during the first live bulk test.

---

### D-4 — per-table GRANTs never restricted `service_role` (low)

**Not exploitable today. Worth fixing so the comments stop describing an
intention as a state.**

Every table migration ends with something like:

```sql
REVOKE ALL ON public.x FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON public.x TO service_role;
-- Deliberately no DELETE: a receipt is a record of something that happened.
```

The `REVOKE` names three roles and `service_role` is not among them, so the
`GRANT` is **additive against privileges Supabase already applied at table
creation**. Checked against `transfers`, `consents`, `transfer_documents` and
`audit_log`: all four show `DELETE` and `TRUNCATE` for `service_role`.

So the "deliberately no DELETE" comments describe an intention that nothing
enforces — the same shape as D-1, where `ON DELETE SET NULL` stated something
the database forbade.

**Why this is low and not higher.** `audit_log` is genuinely append-only: the
`audit_log_no_mutation` trigger rejects every `UPDATE` and `DELETE` regardless
of grants, and that is the control actually holding the line. `transfer_documents`
and `consents` have no such trigger, so a bug or a compromised service key could
delete receipts or consent records — but a compromised service key can already
insert and update freely, which is worse.

**Fix, when picked up.** Add `REVOKE DELETE, TRUNCATE ... FROM service_role` to
the tables that should not have it, exactly as `0017_transfer_batches.sql`
already does, and verify with `information_schema.role_table_grants` rather than
by reading the migration. Decide deliberately for each table: the retention
sweeps legitimately delete `consent_tokens` and `employees_ref`, so those two
need `DELETE` and should keep it.

Found while writing `0017`, whose own comment made the same false claim before
the revoke was added.

---

The last two are the only ones that are purely work rather than waiting.

---

## Closed — detail

### M-4 (remaining L-tier items) — CLOSED

Four items done; one accepted with no action.

**Silent truncation of the aggregate audit view.** A company with more than
`AUDIT_TRANSFER_SCOPE_LIMIT` transfers had its oldest silently excluded, and
nothing in the response said so — a reader could not distinguish a transfer
with no history from one outside the scope, since both render as an empty
page. `query_trail` now returns `scope_complete`, the response carries it, and
the cap is logged with the setting name.

Two bugs surfaced while fixing it. `_assert_company_scope` also fetches the
capped list, so every *single-transfer* query would have reported an incomplete
scope — the cap means incompleteness only when the list builds the scope, not
when it verifies one. And that fetch ran before the `transfer_id` early return,
so the list was loaded even when unused; returning first fixed the flag and
removed a query from every single-transfer request.

**The delivery grant is not single-use.** The portal claimed it was. The grant
is a signed statement verified without calling us, and nothing records that one
has been spent — the nonce exists so the *receiving* company can detect replay,
which is their check, not our guarantee. Until it expires, whoever holds it can
deliver with it. Corrected, with a note on the page so the claim cannot return.

**Grant textarea had no accessible name.** Label was visual only, no
`htmlFor`/`id`. A screen reader announced an unnamed box containing a long
opaque string, on the one value that is shown once and must be copied.

**`SyntaxWarning` in `scripts/run_sql_script.py`.** `\e`, `\s`, `\p` read as
invalid escapes in a docstring documenting psql meta-commands. Raw strings now;
these become errors in a future Python.

**`pip` advisory — accepted, no action.** It affects the installer, which is
build tooling and is not part of the deployed application. Revisit if pip ever
enters a runtime path.

---

### D-1 — `ON DELETE SET NULL` on `audit_log` could never fire — CLOSED

**Resolved by migration `0016_audit_log_restrict.sql`** and by adopting
`deactivated` as the way to retire a company. Two claims in the original
finding were wrong and are corrected below.

#### The defect

`audit_log.company_id` and `audit_log.transfer_id` were declared
`ON DELETE SET NULL` (`0006_audit_log.sql`). Nulling a column is an `UPDATE`,
and the `audit_log_no_mutation` trigger rejects every `UPDATE` and `DELETE` on
that table, so the two clauses contradicted each other and neither could run.
Observed while removing a leftover test company (M-2):

```
Table public.audit_log is append-only; UPDATE is not permitted
```

**The trigger was right to refuse.** `audit_canonical_payload()` hashes
`company_id` and `transfer_id` into `record_hash`, so nulling either would
leave the stored hash no longer matching the row. `verify_audit_chain()` would
then report `record content was altered` on those rows permanently — a report
indistinguishable from genuine tampering. Allowing the `SET NULL` would have
meant routine housekeeping could manufacture evidence of an attack.

So the *declaration* was the defect, not the trigger. It stated an intent the
database forbids, and the next person to read it would have believed it.

#### Correction 1 — denormalising would not have enabled deletion

The finding offered a denormalised snapshot as the route to making companies
deletable. It was not. `audit_log` was the only table using `SET NULL`;
every other reference already refuses:

| Table | Column | On delete |
|-------|--------|-----------|
| `employees_ref` | `source_company_id` | RESTRICT |
| `transfers` | `from_company_id`, `to_company_id` | RESTRICT |
| `consents` | `transfer_id`, `company_id` | RESTRICT |
| `company_users`, `company_api_keys` | `company_id` | CASCADE |

A company that has done anything at all was already undeletable and would have
stayed so. Dropping the audit foreign keys would only have helped a company
with audit entries and nothing else — one that registered and never acted,
which is exactly and only the M-2 case. Making deletion genuinely possible
would have required dropping RESTRICT from `transfers` and `consents` too, and
consents are the legal evidence least appropriate to make deletable.

#### Correction 2 — this was never a DPDP erasure problem

The finding claimed the collision "collides with the DPDP erasure obligation".
It does not. The DPDP protects **Data Principals, who are individuals**; a
company has no erasure right under it. The personal data in this system is:

- **`company_users`** — CASCADEs, so it is erased with the company row.
- **`employees_ref`** — erased by `purge_employee_references()`, which needs no
  company deleted.

Employee erasure already worked and never depended on this.

#### What was done

1. **`RESTRICT` on both foreign keys** (`0016`). Changes no behaviour — the
   delete was already impossible — but makes the refusal a stated rule
   enforced at the right layer, consistent with the four neighbouring tables,
   and produces an error naming the constraint instead of a trigger collision:

   ```
   update or delete on table "companies" violates foreign key constraint
   "audit_log_company_id_fkey" on table "audit_log"
   ```

   `COMMENT ON CONSTRAINT` records why on each, since `RESTRICT` reports only
   the constraint name.

2. **Retiring a company is a status change, not a delete.** `company_status`
   already had `'deactivated'` ("permanently offboarded"), reached by the
   `rejected` decision from `pending_verification` through the admin review
   path — which requires a reason, writes a `company_verification_decisions`
   row and an audit entry. Deleting the row would destroy the accountability
   record the platform exists to produce.

   Note this is **terminal**: `reinstated` applies only from `suspended`, so a
   deactivated company cannot be restored through the API.

3. **M-2's leftover company retired.** `Owner Flow Ltd 4927` (`ad5fcb3d`) had
   no users, no API keys, no transfers and two `session.started` entries. It is
   now `deactivated` with a recorded reason and a decision record. Its audit
   entries are intact and both hash chains verify.

---

## Closed

| ID | Finding | Resolution |
|----|---------|-----------|
| C-1 | Verification gate defined but applied to no endpoint; an unverified company could create transfers and trigger consent emails | Gate applied to 14 endpoints, plus a service-level check on the requesting company. Commit `f273aff` |
| H-1 | All 9 transfer endpoints unlimited; company directory fully enumerable (108/108 discovered) | Four per-company budgets, tightest on the directory lookup. Commit `98cce70` |
| H-2 | `POST /consent/requests` unlimited; per-token OTP cap reset by re-minting, so one company could send unbounded mail to an employee | Durable per-transfer budget counted in the database, plus a per-company route limit. Commit `5dd42c7` |
| M-1 | Dashboard list derived each row's side from a session read once at mount | Session re-read with the data it describes. Commit `d6164ca` |
| M-2 | A leftover test account (`owner4927@ownerflow.co`) reused the fixture password hardcoded in the test suite, making it readable by anyone with repository access | Account and its API key deleted. The company row is retained deliberately — see D-1 — and the company is now `deactivated` with a recorded reason, which is how a company is retired. Its audit history survives, which is the point |
| M-3 | `/dashboard/new` rendered to anyone; a signed-out visitor could type a third party's personal data into a form that could not succeed | Session check on mount, unverified companies told why. Commit `d6164ca` |
| M-5 | No `Strict-Transport-Security` header | Sent in production only — see `HSTS_MAX_AGE_SECONDS` |
| M-6 | `TrustedHostMiddleware` allowed `*.onrender.com`, i.e. every other Render customer's hostname | Driven by `ALLOWED_HOSTS`; production refuses to start without it |
| L-5 | No production guard on `BACKEND_CORS_ORIGINS`; the localhost default would have shipped | Production rejects wildcard, plaintext and loopback origins at startup |
| D-3 | **Withdrawal could never be completed.** `create_withdrawal_request` minted a token, wrote an audit entry and returned the plaintext, but never called the notifier - and the router discards the plaintext while the response carries no token by design. The token was created and immediately unreachable by anyone. There was no withdrawal email template and no notifier method: the delivery step was never built. The endpoint answered `201`, the response included a masked `sent_to` implying delivery, and the portal displayed "Check your email". Found by attempting a live withdrawal; no email arrived because none was ever sent. This broke a promise carried in both published consent notices and sealed into every consent record - *"It is as easy to withdraw as it is to give"* - and with it DPDP s.6(6). Granting worked; withdrawing was impossible | Template, notifier method on both senders, and the call site added. Tests assert that a request actually sends, that the message is about stopping rather than approving, and that it does not promise a recall it cannot perform. Nothing caught this because no test asserted a send |
| D-2 | `EMAIL_FROM` defaulted to Resend's shared sender, which delivers only to the provider account owner. Found by a real `NotificationError` on a consent request to a non-owner address: Resend answers 403, which is correctly treated as permanent. In production every consent request to every employee would have failed while each failure looked isolated and the service reported itself healthy | Production refuses to start on an unverifiable sender domain, by domain rather than by exact address |
| — | One process-wide Supabase client shared across the request threadpool, corrupting its connection pool above ~20 concurrent callers (intermittent 500s and read timeouts) | Thread-local clients. Commit `cbe3ff0` |

---

## Deployment settings that production refuses to start without

Production will refuse to start until these are set. That is deliberate: each
has a development default that is silently wrong in production, and a service
with a loopback CORS origin and no Host validation starts cleanly and looks
healthy.

```
ENVIRONMENT=production
ALLOWED_HOSTS=docflow-api.onrender.com
BACKEND_CORS_ORIGINS=https://docflow-portal.vercel.app
COOKIE_SECURE=true
EMAIL_FROM=noreply@your-verified-domain.com

# Emailed to an EMPLOYEE. Loopback and http are refused: nothing on our side
# reveals a dead link, because we are never the recipient.
CONSENT_PORTAL_URL=https://docflow-portal.vercel.app/consent
PASSWORD_RESET_URL=https://docflow-portal.vercel.app/reset-password

# No default is safe. Behind a proxy, false keys every anonymous rate limit
# to the proxy's own address and collapses them into one bucket; directly
# exposed, true lets a client spoof X-Forwarded-For and reset its own budget.
TRUST_PROXY_HEADERS=true

# Otherwise production keys are minted 'dfk_test_', which is what someone
# reads to decide whether a leaked key is serious.
API_KEY_ENVIRONMENT=live
```

### Secrets: two rules enforced in every environment

The five long-lived secrets — `SECRET_KEY`, `BLIND_INDEX_PEPPER`, `OTP_PEPPER`,
`SWEEP_TRIGGER_TOKEN`, `AUDIT_OVERSIGHT_TOKEN` — must not contain a placeholder
marker, and must all differ from one another.

Both are checked everywhere, not just in production, because neither is about a
development default. Every placeholder in `.env.example` is 36 characters, so
all five satisfied the 32-character minimum: copying the file and filling in
only the database credentials produced a service that started, signed sessions
with a value published in this repository, and reported itself healthy. That is
worse than an unset variable, which fails loudly.

Reuse is the same shape. Sharing one value across `SECRET_KEY` and
`BLIND_INDEX_PEPPER` means a single disclosure breaks both session signing and
the blind index over employee email addresses — and that index is what stops
the database revealing which employees are in it.

### COOKIE_DOMAIN — not guarded, and needs a decision

Deliberately has no startup check: the correct value depends on a deployment
topology the process cannot observe, so a guess would be worse than a
documented default.

| Layout | Value |
|--------|-------|
| Portal and API on the same host | leave empty (host-only cookie, the tighter default) |
| Different subdomains of one domain, e.g. `portal.example.com` + `api.example.com` | the shared parent, `.example.com` |
| Unrelated domains | a cookie cannot be shared; this will not fix it |

Getting it wrong fails silently: sign-in returns 200, `Set-Cookie` is sent, the
browser discards it because the domain does not match, and every later request
is anonymous. It presents as sessions expiring instantly rather than as
misconfiguration. Never set it to a public suffix.

`EMAIL_FROM` must be on a domain verified with the email provider. The default,
`onboarding@resend.dev`, is a shared sender that delivers only to the address
owning the Resend account - so it works in development and fails for every real
employee. Production refuses to start on it, and on any reserved domain.

**Check the health probe before deploying.** `ALLOWED_HOSTS` is enforced on every
request, so if the platform's health check arrives with a different `Host`
header than the public hostname, it will receive a 400 and the deploy will be
marked unhealthy. Add whatever host the probe uses to the list.

`HSTS_MAX_AGE_SECONDS` defaults to one year and `HSTS_INCLUDE_SUBDOMAINS` to
true. `preload` is deliberately not sent: it bakes the domain into browser
binaries, covers every subdomain, and is slow to reverse.
