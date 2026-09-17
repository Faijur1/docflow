# Security audit findings

Findings from the full-project audit, with what has been done about each. Open
items are the ones that still need a decision or a change.

Severity is about consequence if exploited, not about effort to fix.

---

## Open

### D-1 — `ON DELETE SET NULL` on `audit_log` can never fire (medium)

**Needs a retention-policy decision before production.** Not blocking today.

`audit_log.company_id` and `audit_log.transfer_id` are declared
`ON DELETE SET NULL` (`0006_audit_log.sql`). Nulling a column is an `UPDATE`,
and the `audit_log_no_mutation` trigger rejects every `UPDATE` and `DELETE` on
that table. The two clauses therefore contradict each other and neither can run.

Observed while removing a leftover test company (M-2 below):

```
Table public.audit_log is append-only; UPDATE is not permitted
(attempted on row id d54bf725-...)
```

The delete rolled back atomically, so nothing was corrupted.

**The trigger is right to refuse.** `audit_canonical_payload` includes
`company_id` in the hashed payload, so nulling it would leave `record_hash` no
longer matching the row. `verify_audit_chain()` would then report
`record_hash mismatch: row content was altered` on those rows permanently — and
that report is indistinguishable from genuine tampering. Allowing the `SET NULL`
would mean routine housekeeping could forge evidence of an attack.

**Consequences as things stand**

- No company or transfer that has ever appeared in the audit log can be deleted.
- That collides with the DPDP erasure obligation the retention sweeps exist to
  serve: they erase employee references, document metadata and consent tokens,
  but a company row referenced by any audit entry is now undeletable.
- The failure is a confusing runtime error rather than a stated policy.

**Direction preferred by the owner:** audit entries should survive company and
transfer deletion — accountability outweighs referential tidiness. Two ways to
express that, to be chosen deliberately:

1. **`ON DELETE RESTRICT`.** Makes the current behaviour explicit and
   intentional. Deleting a company that has audit history becomes a stated
   refusal rather than a trigger collision. Erasure of *personal* data still
   works, because the personal data lives in `employees_ref`, not here.
2. **Denormalise.** Drop the foreign keys and store what the entry needs
   (company name as it was at the time) alongside the id. The audit entry stops
   depending on a row that may be erased later, which is closer to what an audit
   record is for — but it duplicates data and needs care so the snapshot cannot
   be used to reconstruct erased personal data.

Either way the fix is a migration plus a decision about what erasure means for a
*company* as distinct from a *person*. Do not change the schema before that
decision is made.

### M-4 (remaining L-tier items)

See the session notes: `pip` advisory (tooling only, not shipped), delivery grant
"single-use" wording, unlabelled textarea on the grant panel, silent truncation
of the aggregate audit view beyond `AUDIT_TRANSFER_SCOPE_LIMIT`, and the
`SyntaxWarning` in `scripts/run_sql_script.py`.

---

## Closed

| ID | Finding | Resolution |
|----|---------|-----------|
| C-1 | Verification gate defined but applied to no endpoint; an unverified company could create transfers and trigger consent emails | Gate applied to 14 endpoints, plus a service-level check on the requesting company. Commit `f273aff` |
| H-1 | All 9 transfer endpoints unlimited; company directory fully enumerable (108/108 discovered) | Four per-company budgets, tightest on the directory lookup. Commit `98cce70` |
| H-2 | `POST /consent/requests` unlimited; per-token OTP cap reset by re-minting, so one company could send unbounded mail to an employee | Durable per-transfer budget counted in the database, plus a per-company route limit. Commit `5dd42c7` |
| M-1 | Dashboard list derived each row's side from a session read once at mount | Session re-read with the data it describes. Commit `d6164ca` |
| M-2 | A leftover test account (`owner4927@ownerflow.co`) reused the fixture password hardcoded in the test suite, making it readable by anyone with repository access | Account and its API key deleted. The company row could not be deleted — see D-1 — but is inert: no users, no keys, `pending_verification`, so C-1 blocks it |
| M-3 | `/dashboard/new` rendered to anyone; a signed-out visitor could type a third party's personal data into a form that could not succeed | Session check on mount, unverified companies told why. Commit `d6164ca` |
| M-5 | No `Strict-Transport-Security` header | Sent in production only — see `HSTS_MAX_AGE_SECONDS` |
| M-6 | `TrustedHostMiddleware` allowed `*.onrender.com`, i.e. every other Render customer's hostname | Driven by `ALLOWED_HOSTS`; production refuses to start without it |
| L-5 | No production guard on `BACKEND_CORS_ORIGINS`; the localhost default would have shipped | Production rejects wildcard, plaintext and loopback origins at startup |
| D-3 | **Withdrawal could never be completed.** `create_withdrawal_request` minted a token, wrote an audit entry and returned the plaintext, but never called the notifier - and the router discards the plaintext while the response carries no token by design. The token was created and immediately unreachable by anyone. There was no withdrawal email template and no notifier method: the delivery step was never built. The endpoint answered `201`, the response included a masked `sent_to` implying delivery, and the portal displayed "Check your email". Found by attempting a live withdrawal; no email arrived because none was ever sent. This broke a promise carried in both published consent notices and sealed into every consent record - *"It is as easy to withdraw as it is to give"* - and with it DPDP s.6(6). Granting worked; withdrawing was impossible | Template, notifier method on both senders, and the call site added. Tests assert that a request actually sends, that the message is about stopping rather than approving, and that it does not promise a recall it cannot perform. Nothing caught this because no test asserted a send |
| D-2 | `EMAIL_FROM` defaulted to Resend's shared sender, which delivers only to the provider account owner. Found by a real `NotificationError` on a consent request to a non-owner address: Resend answers 403, which is correctly treated as permanent. In production every consent request to every employee would have failed while each failure looked isolated and the service reported itself healthy | Production refuses to start on an unverifiable sender domain, by domain rather than by exact address |
| — | One process-wide Supabase client shared across the request threadpool, corrupting its connection pool above ~20 concurrent callers (intermittent 500s and read timeouts) | Thread-local clients. Commit `cbe3ff0` |

---

## Deployment settings introduced by M-5, M-6 and L-5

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
```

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
