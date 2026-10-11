# Multi-user HR, location routing and notifications — design

Status: **scoped and decided. Nothing built.**

Individual logins for HR staff, requests routed to the branch that can act on
them, a shared claim queue so two people do not do the same work, and a digest
telling them there is something to do.

Written against the codebase at `a6d9c99`, by reading `company_users`,
`companies`, the registration and consent flows, and the existing admin review
path — not from recollection.


## Decisions taken

| Question | Decision |
|----------|----------|
| Company ID at login | **Dropped.** Login stays email + password. The code is for invites, quoting and manifest references |
| Employee location | **Tag on arrival**, by an Admin. No employee roster yet |
| Company ID format | **Brand-free.** Random, ambiguity-safe alphabet. Branding waits for the name |
| Notifications | **Digest**, not per request |
| Registration email | Individual **or** generic, on the company's own domain |
| Verification | Corporate domain → prove control of the address. No corporate domain → GST/CIN and manual approval |
| Invite acceptance | OTP after the password is set, mirroring the consent flow |


## What already exists

A third of this is built. Worth separating so it is not rebuilt.

**Multi-user per company works today.** `company_users` holds many users per
company with roles `owner` / `admin` / `member`, individual password hashes,
lockout state and `disabled_at`. `UserService.create_company_user` exists.

**What is missing is the invite path.** Only registration calls that function,
so in practice every company has exactly one user.

**`email_verified_at` exists and nothing reads it.** No code consults it at
sign-in or anywhere else. It is currently decorative, and requirement 6 gives
it a job.

**Company verification is mostly built.** `companies` already carries `cin`,
`pan` and `gstin` with format validators (CIN 21 characters, GSTIN 15 starting
with two digits). `company_status` already runs
`pending_verification → verified / suspended / deactivated`. Registration
already starts in `pending_verification`. The admin console already has a
review queue and a `decide()` path that requires a reason and writes both a
`company_verification_decisions` row and an audit entry.

**And the "cannot transact until verified" rule is already enforced** — that
was finding C-1, and the gate is applied to 14 endpoints plus a service-level
check. Requirement 6 does not need to build that; it needs to decide what
evidence reaches the existing queue.

### The gap this turns up: `verified_domain` verifies nothing

`companies.verified_domain` is accepted on the registration payload. It is
validated for *shape* — `_validate_domain` lowercases it, strips `www.` and
checks it looks like a domain — but nothing proves the registrant controls it.
A registrant can sign up as `hr@gmail.com` and assert
`verified_domain = "infosys.com"`; the value is well-formed and untrue.

That is the same shape as D-1 and D-4: a name asserting a property the system
does not enforce. Requirement 6 is the natural moment to fix it, and the fix is
small:

- **`claimed_domain`** — derived from the registrant's email address, never
  accepted as a separate field. Taking it separately is what allows the claim
  and the mailbox to disagree.
- **`verified_domain`** — written only by the verification flow, never by
  registration input. The name becomes true.


## 1. Company public code

`companies.public_code`, unique, generated at registration.

**Brand-free**, per the decision: a rename would otherwise change the prefix of
every code after they have been printed, emailed, pasted into manifests and
read down a phone. Reissuing breaks anything that stored one; not reissuing
leaves the old product's name in circulation.

**Ambiguity-safe alphabet.** Excludes `I`, `1`, `O`, `0`; these get dictated
aloud and typed by someone who did not choose them. Crockford's base32 set is
the obvious choice.

**Not a secret.** It appears on invites and in manifests. It identifies, it does
not authorise — which is exactly why it is not part of login.

Where it earns its place:

- **The bulk manifest's `from_company_id` column currently needs a raw UUID.**
  `4M7K9X2N` is typable; `3f8a1c04-7b2e-4d19-9a55-c61d0e2f4b87` is not. The
  parser should accept either.
- Quoting a counterparty to support
- Addressing an invite

Existing rows need a backfill in the same migration that adds the column, since
it is `NOT NULL UNIQUE`.


## 2. Locations

```
company_locations
  id
  company_id   → companies (RESTRICT)
  name         text
  code         text        -- optional short code
  archived_at  timestamptz -- retire without deleting
  UNIQUE (company_id, lower(name))
```

**A table, not a text column on each side.** Free text compared by equality
fragments — "Mumbai", "mumbai", "Mumbai " — and the failure is silent: nothing
routes and nobody is told why. A foreign key makes a mismatch impossible to
express.

`archived_at` rather than deletion, because `company_users` and `employees_ref`
will reference it and those references outlive the branch.

**Locations stay optional per company.** A company with no locations configured
behaves exactly as today: everyone sees everything. Routing must never be a
prerequisite for using the product, and most pilot companies will have one
office.


## 3. Invites, with OTP

```
company_user_invites
  id
  company_id   → companies (RESTRICT)
  email        text          -- lowercased, the address being invited
  full_name    text
  role         public.company_user_role
  location_id  → company_locations (RESTRICT, nullable)
  invited_by   → company_users
  token_hash   text          -- sha256 of the link token
  expires_at   timestamptz
  -- OTP, the second step (requirement 7)
  otp_hash     text
  otp_sent_at, otp_expires_at
  otp_attempts smallint
  otp_sends    smallint
  consumed_at, invalidated_at, invalidation_reason
  created_at
```

**The shape is copied from two places that already work.** The token half
mirrors `password_reset_tokens` (hashed, single-use, expiring, with an
invalidation reason). The OTP half mirrors `consent_tokens`, which already
carries `otp_hash`, `otp_attempts`, `otp_sends` and their CHECK constraints —
and `app/core/otp.py` already provides `generate_otp`, `hash_otp` (peppered per
token id) and `verify_otp`. Neither needs inventing.

### Why OTP after the password, not before

Requirement 7 puts it after, and that is the right order. The link proves the
invitee opened an email. The password is what they will use. The OTP proves the
mailbox is still theirs *at the moment the credential is created* — which is
the thing worth proving, and it sets `email_verified_at`, giving that column
its first real use.

The account is created **disabled and unverified**, and activated only when the
OTP is accepted. A half-finished invite leaves no usable login.

### Acceptance must not become an oracle

An invite link that is expired, consumed or invalid all answer the same way. A
response that distinguishes them tells whoever holds a guessed token whether it
was ever real, and tells an attacker which addresses have been invited.


## 4. Company verification (requirement 6)

The existing `pending_verification` status and admin review queue do the work.
What is new is **which evidence path a registration is on**, so the reviewer
knows what to check.

```
companies
  + public_code         text UNIQUE NOT NULL
  + claimed_domain      text          -- derived from the registrant's email
  + domain_verified_at  timestamptz   -- set only by the verification flow
  + verification_path   text          -- 'domain' | 'documents'
```

### The branch

**Corporate domain** (not on the free-provider list) → send a code to the
registering address. Proving control of `hr@acme.com` is the Slack model, and it
is what requirement 6 describes.

**Free provider** (`gmail.com`, `yahoo.*`, `outlook.*`, …) → GST and/or CIN
required at registration, and the company waits for manual approval. The format
validators already exist; what changes is that on this path at least one becomes
**required rather than optional**.

### Two honest limits, worth stating rather than discovering

**The free-provider list is never complete.** A company on a niche provider
looks corporate; a company on a self-hosted vanity domain looks corporate and
is. The list is a **routing hint that decides which evidence to ask for** — it
is not a security control, and must not be described as one.

**Proving control of a mailbox is not proving a company exists.** Receiving mail
at `hr@acme.com` shows someone controls that address. It does not show the
company is real, still trading, or that the person is authorised to act for it.
That is what GST/CIN and a human reviewer are for. Domain verification narrows
impersonation of a *domain*; it does not establish legitimacy.

So **manual approval stays on both paths** for the pilot. The schema supports
automating the documents path later — a verification provider's response would
land in the existing `company_verification_decisions.evidence` — without
changing the state machine.

### Requirements 5 and 6 read together

Requirement 5 says the first email may be individual or generic "as long as it
is on the company's own domain". Requirement 6 allows companies that have no
corporate domain at all. The resolution:

- **Corporate-domain path:** the address must be on the claimed domain, and the
  claimed domain is *derived from that address* rather than typed separately, so
  the two cannot disagree. Generic (`hr@`, `info@`) and individual are both
  fine.
- **Free-provider path:** there is no company domain to be on. The constraint
  does not apply; documents carry the weight instead.

After registration, **every subsequent user arrives by invitation** with their
own address. Shared logins are a day-one convenience and a permanent audit
problem: `audit_log.actor_id` resolving to an account four people use makes the
trail describe a mailbox rather than a person.


## 5. The claim queue

```
transfer_assignments
  id
  transfer_id   → transfers (RESTRICT)
  company_id    → companies (RESTRICT)   -- WHOSE queue
  claimed_by    → company_users
  claimed_at, released_at, release_reason
  UNIQUE (transfer_id, company_id) WHERE released_at IS NULL
```

### Why not columns on `transfers`

Two reasons, and both matter.

**`transfers.status` is a state machine shared by both companies**, enforced by
`tg_transfers_guard_status` and the immutability guards. Claiming is one
company's internal work assignment, not a stage of the transfer. Putting it
there means an internal queue action mutates trigger-guarded shared state.

**Both parties have work.** The releasing company uploads; the receiving company
collects. A single `claimed_by` column cannot express two queues, and adding two
sets of columns is the same table doing two jobs badly.

### The partial unique index is the concurrency control

Two HRs clicking at the same moment is the normal case, not the edge case. The
second insert violates the index, and the API turns that into "already claimed
by ..." rather than two people working the same request.

Claims are audited: `transfer.claimed`, `transfer.released`, `transfer.reassigned`.


## 6. Location routing

Both sides get a `location_id`:

- **`company_users.location_id`** — set by the Admin at invite time
- **`employees_ref.location_id`** — nullable, tagged on arrival by an Admin

### Why the employee's location cannot come from the request

`employees_ref` is created by the **receiving** company through
`find_or_create_employee_ref`, from data the new employer typed. The new
employer does not know which branch of the old employer someone worked at, and
if they asserted it they would be asserting a fact about another company's
internal structure — the same objection as **D-5**.

So a request for an untagged employee arrives **unassigned**, an Admin routes
it, and tagging the employee record makes the next request route itself.

### Enforcement

The location predicate goes **in the query**, next to the existing company
filter. `list_transfers` already states the rule: *"The company filter is part
of the query, not a post-filter in Python. A forgotten post-filter returns other
tenants' rows."* The same applies here.

**`GET /transfers/{id}` needs the same scope, and that is the part most likely
to be missed.** The failure mode is a member of branch A reading branch B's
transfer by direct id — invisible to any test that only checks the list. It
needs its own test, because this is precisely the shape of **C-1**: a gate that
existed and was applied to no endpoint.

Admins bypass the location filter by design; that is the escalation path.

### Corrected while building step 5

**Only the releasing direction is filtered.** This section originally implied
both. `employees_ref` is keyed to `source_company_id` — the *former* employer —
so the branch recorded there is a fact about the releasing company's structure.
It says nothing about which of the *receiving* company's branches should handle
their own request, and showing it to them would be the D-5 objection again. The
receiving side therefore sees all of its own requests and divides them with the
claim queue instead. Routing the receiving side would need a different key
(`transfers.initiated_by_id` → that user's branch) and is not built.

**Four callers are unrestricted, not one.** An owner or admin bypasses by
design, as above. An API key has no branch, and filtering one would break every
integration. A person with no branch is at a company not using branches, where
filtering would empty their list — which is every company today. Only a
branch-assigned member is restricted.

**An untagged employee's transfer is visible to owners and admins only.** Null
means "nobody has said yet", so no branch may assume it is theirs. This is why
the admin surface below is not optional.

### Surface this step needed that section 6 did not list

- `employees_ref.location_id`, with a **composite foreign key** on
  `(source_company_id, location_id)` so a branch must belong to the company
  doing the tagging. Verified against the live database, not just the stub.
- `GET /employees` and `PUT /employees/{id}/location`, both gated on
  `locations:manage` (owner/admin). **Reading is gated as tightly as writing:**
  a list of every former employee and their branch *is* the cross-branch view
  the filter denies, and obtaining it from another endpoint is how C-1
  happened.
- `?untagged=true` as the admin's work queue. Without it, transfers for
  untagged employees sit unseen by every branch member, with nobody aware.


## 7. Digest notifications

Least specified, and deliberately last: it is blocked on the sender domain
regardless.

**Per-request email does not survive bulk.** A 50-row manifest against a branch
with 10 HRs is 500 emails from one upload. Bulk creation already exists, so this
is arithmetic rather than speculation.

The digest needs state — "what has this recipient already been told about":

```
notification_digests
  company_id, location_id (nullable)
  last_sent_at
  watermark        -- newest item included last time
```

One digest per (company, location) rather than per user, so ten HRs at a branch
generate one send fanned out to ten addresses rather than ten independent
schedules.

The reminder for unclaimed items is the same mechanism with a different
predicate, and belongs in `app/jobs/sweeps.py` alongside the existing seven —
which already run in dependency order under an authenticated trigger.

**This is the first company-facing email in the product.** All four existing
templates are employee-facing (consent, withdrawal, OTP, password reset). It
needs its own rate-limit bucket; the per-company consent budget is a different
thing protecting a different person.


## 8. Edge cases

| Case | Decision |
|------|----------|
| **Employee with no location** | Unassigned queue, Admin-visible, explicitly labelled. A request nobody can see is worse than one everybody can see |
| **HR with no location** | Location **required at invite time** for the HR role. Null-as-all-locations is a silent privilege escalation; null-as-nothing is an empty dashboard and a support ticket |
| **Company with one HR or one location** | Locations optional. No locations configured → everyone sees everything, exactly as today |
| **Last Admin disabled or removed** | Refuse. Otherwise nobody can see the unassigned queue or invite anyone |
| **Location archived with rows attached** | `RESTRICT` plus `archived_at` — gone from pickers, existing references still resolve |
| **HR moves branch** | Open: claims follow them, or auto-release? |
| **Employee moves branch** | Open: re-route history, or leave it |
| **Claim on a terminal transfer** | Refuse — nothing to work on |
| **Stale claim** | Auto-release after N hours, or Admin override. Someone claims and goes on leave |
| **Invite to an address that already has an account** | Same neutral answer as any other invite outcome. Emails are globally unique, so this is also "already at another company" |
| **Invite accepted after the inviter is disabled** | Invite stays valid; it was issued by the company, not the person |
| **Company still `pending_verification`** | Invites may be issued, but nothing transactable — the C-1 gate already refuses the rest |


## 9. Build order

Each step is testable before the next.

1. **`company_locations` + management endpoints.** Admin only. No email, no
   dependency on anything unbuilt.
2. **Invite flow**, including the OTP step. First real use of
   `email_verified_at`. Email-dependent, so live-testable only to the one
   address Resend will deliver to.
3. **Company verification.** Free-provider detection, the evidence branch, and
   the `claimed_domain` / `verified_domain` correction. The review queue and
   status machine already exist.
4. **`transfer_assignments`.** Claim, release, reassign. **No email at all**, so
   fully testable today.
5. **Location routing** on `GET /transfers` and `GET /transfers/{id}`, with the
   direct-id test.
6. **Digest notifications.** Blocked on the sender domain; last for that reason.

Steps 1, 4 and 5 need no email and can be verified end to end now. Steps 2, 3
and 6 are partly unverifiable until the domain exists — which is worth knowing
in advance, since D-2 and D-3 were both found only by sending real mail.


## 10. Open questions

1. **Digest cadence** — fixed interval, or first-item-then-quiet-period?
2. **Free-provider list** — vendored and maintained here, or a dependency? It
   will be wrong sometimes either way.

### Decided while building step 4

**Stale claims — no automatic release.** `claimed_at` makes staleness visible
and an owner or admin reassigns. A sweep was rejected because releasing work
that is genuinely in progress is worse than a queue entry that merely looks
idle, and it would need a scheduled job that does not exist.

**A user's claims survive their deactivation and any branch change.** A claim
records who was doing the work, which stays true afterwards; deactivation
already stops them signing in, so the work just needs reassigning. Auto-release
was rejected because it silently rewrites an assignment record and couples user
management to the transfer queue.

**Both companies get a queue.** `company_id` on the assignment is whose queue
it is, so the releasing and receiving sides claim independently. Neither sees
the other's assignment: who covers which branch is staffing information, and
the counterparty has no use for it that justifies the leak. Enforced by the
service scoping every read to the authenticated company, and tested at the
route because it is the route that supplies that argument.

**Assignment appears in the transfer list and detail responses now**, not in
step 5. Without it there is no way to see that a claim took effect, which would
have left step 4 unverifiable end to end.
