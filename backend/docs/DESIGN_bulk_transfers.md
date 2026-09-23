# Bulk transfer creation — design

Status: **built and verified live.** Creation, consent and both UIs are in.
Bulk collection remains explicitly deferred.

A receiving company uploads a CSV manifest of people it has hired and where they
came from, and the platform creates one transfer request per row.


## Decisions

Six questions were raised during scoping. The answers below narrow this to a
feature that builds on the existing flow rather than beside it.

| Question | Decision |
|----------|----------|
| Direction | **Receiving company only.** No direction-model change. The authenticated company remains `to_company_id`, exactly as today |
| Files | **Manifest only.** Documents are uploaded after consent, through the existing per-document endpoint. No pre-consent staging, no new custody state, no new notice version |
| Destination naming | **Company id only.** Names are never resolved server-side |
| Scale | **50 rows per batch**, to be raised once proven |
| Consent volume | Per-company hourly limit raised; the per-transfer budget (H-2) unchanged |
| Bulk collection | **Explicitly deferred** |

Two conflicts found during scoping are resolved by these answers rather than
worked around:

- The **direction model** stands untouched. A company still cannot create a
  transfer that delivers to someone else.
- **Consent-before-documents** stands untouched. Nothing arrives on the platform
  before the employee has agreed, so notice v2.0.0 remains accurate and no new
  version is needed.

### Why destination-by-id, restated

A CSV of 500 company *names* resolved server-side would be 500 directory lookups
in one request — a better enumeration tool than the endpoint H-1 locked down,
bypassing its hourly budget and returning match/no-match per row. Requiring the
id means the caller already knows who they are addressing, which is the same
property the single-transfer flow has today.


## Processing is asynchronous, and here is the measurement

`create_transfer` performs roughly five database round trips per row. Measured
against the live database from this machine: **146 ms median, 461 ms worst** per
round trip.

| Rows | Median | Worst |
|------|--------|-------|
| 50 | ~36 s | ~115 s |

So a 50-row batch cannot be processed inside its upload request. It would hold a
connection for half a minute or more, and a platform timeout mid-run would leave
rows half created with nothing recording which.

There is no worker process, and the deployment target is a 512 MB instance. The
shape that fits is the one already used twice in this codebase:

1. **Persist first, in one round trip.** The batch and all its rows are written
   as `pending` in a single insert, and the request returns in roughly the time
   of one round trip.
2. **Process in a `BackgroundTask`**, the same mechanism that releases document
   bytes after a collection response is delivered.
3. **Make it resumable**, because a free-tier instance can be recycled
   mid-batch. Every row's outcome is written as it completes.

### Correction: the platform cannot resume on its own

This was written as though a sweep could pick up a stranded batch and finish
it. It cannot, and the reason is the other decision on this page: **the batch
tables hold no personal data.** Continuing a half-finished batch unaided would
require having kept every row's name, address and former employer — the second
copy of the manifest the schema exists to avoid.

So resuming is something the **operator** does, by uploading the same file
again:

- The batch is keyed on the SHA-256 of the bytes, so the same file finds the
  same batch instead of creating a second one.
- Each row carries `"<batch_id>:<row_number>"` as its idempotency key, so a row
  already created returns its existing transfer rather than a duplicate.
- Only rows still `pending` are processed.

An instance recycled mid-batch leaves rows pending rather than lost, and nobody
is emailed twice as a result, because consent requests are a separate explicit
step.

The trade is stated plainly: the platform holds less, and in exchange the
operator has to re-upload a file they already have. A sweep that finished
batches by itself would be a sweep that needed the manifest kept.


## Schema

### `transfer_batches`

| Column | Notes |
|--------|-------|
| `id` | uuid |
| `company_id` | The receiving company. RESTRICT, consistent with every other reference |
| `status` | `pending` / `processing` / `completed` / `partially_failed` / `failed` |
| `row_count`, `created_count`, `failed_count` | Reconciled as rows complete |
| `content_hash` | sha256 of the uploaded bytes, for idempotent re-upload |
| `created_by` | Actor id |
| `created_at`, `started_at`, `finished_at` | |

### `transfer_batch_rows`

| Column | Notes |
|--------|-------|
| `id`, `batch_id`, `row_number` | `row_number` is the line in the operator's own file |
| `status` | `pending` / `created` / `failed` |
| `transfer_id` | Set on success. RESTRICT |
| `error_code`, `error_detail` | Reason only |

**No personal data in either table.** A batch row records a row number and an
outcome, never the employee's name or address. The operator matches failures
against their own file by line number, and a manifest of departing employees is
concentrated enough personal data that the platform should not hold a second
copy of it outside `employees_ref`.

The uploaded CSV itself is never written to disk, never logged, and not retained
after processing. Only its hash survives, for idempotency.


## Flow

### 1. `POST /api/v1/transfers/batches`

`multipart/form-data`, field `file`, a UTF-8 CSV.

Columns: `employee_full_name`, `employee_email`, `from_company_id`,
`requested_documents` (pipe-delimited), and optionally `employee_code`,
`employment_start`, `employment_end`, `delivery_endpoint`.

Read through the existing `_read_capped` helper with a small byte cap; 50 rows
of this shape is a few kilobytes, so anything large is already wrong.

### 2. Validate everything before writing anything

Two passes, neither of which writes:

**Structural** — decodes as UTF-8, has the required header columns, between 1
and 50 data rows. Any failure rejects the whole batch with nothing persisted,
because a malformed file is a mistake to fix and re-upload, not a partial
result.

**Per row** — each row is assembled into a `TransferCreateRequest` and validated
by **the same pydantic model the single-transfer endpoint uses**. This is the
core of the design: no second, looser validator. Email format, document types,
the document cap, date ordering and the endpoint's https rule all come from one
place, and the error shape is the one the API already returns.

Plus two checks the single flow gets for free and bulk does not:

- **Duplicate rows.** The same employee email against the same `from_company_id`
  twice would create two transfers for one person and send them two consent
  emails — which is the harm H-2 exists to prevent, arriving through a different
  door. A duplicate is an error, not a warning.
- **Counterparty verification, batched.** All distinct `from_company_id` values
  are checked in one query rather than one per row, giving the same
  `CompanyNotEligibleError` as today, including the deliberate ambiguity between
  "not found" and "not verified".

Rows failing validation are recorded as `failed` and the rest proceed. A file
where *every* row fails is a `failed` batch, not a `partially_failed` one.

### 3. Persist and return

One insert for the batch, one for all rows. The response carries the batch id,
counts, and every validation failure by row number — so an operator who uploaded
a bad file learns immediately, without polling.

### 4. Process in the background

Per row, call **`create_transfer` unchanged**. Not a reimplementation: it
carries the verification gate, the self-transfer refusal, idempotency, endpoint
validation, employee matching on the blind index, the document cap and the audit
entry. Duplicating any of that is how the two paths drift apart, and the bulk
path would be the one that drifts quietly.

Each row passes `idempotency_key = f"{batch_id}:{row_number}"`, so a resumed or
retried batch cannot double-create. This uses the existing idempotency check on
`(to_company_id, idempotency_key)` with no schema change.

A per-batch cache of company lookups removes one round trip per row; the
remainder are inherent.

### 5. `GET /api/v1/transfers/batches/{id}`

Batch status, counts, and per-row outcomes. Scoped to the creating company.


## Consent, as a separate step

**`POST /api/v1/transfers/batches/{id}/consent-requests`**

Sends a consent request for every row in the batch still awaiting one, calling
`create_consent_request` per transfer.

Deliberately separate from creation, for two reasons. An operator should be able
to check a batch before emailing 50 people, and consent is where the
irreversible outward effect happens: a wrong manifest that created 50 transfers
is a cleanup, a wrong manifest that emailed 50 employees is not retractable.

**One email per employee. This is not negotiable.** DPDP consent is specific,
informed and individual; a batch of 50 is 50 separate decisions, each of which
may be refused or narrowed, and the notice names that employee's own two
companies.

### Rate limiting

The bulk path consumes the **same per-company consent bucket** as the
interactive one, at a raised limit. Giving bulk its own bucket would make it a
bypass for the interactive limit, which is precisely the H-2 harm with an extra
step.

- `RATE_LIMIT_CONSENT_REQUEST_PER_HOUR` raised from 20 to a value that admits a
  batch or two per hour.
- The **per-transfer durable budget stays exactly as it is.** It protects the
  individual employee from repeated requests, and bulk gives no reason to weaken
  it.
- A new `RATE_LIMIT_BULK_BATCH_PER_HOUR`, small, bounding total created
  transfers at batches × 50.


## What this does not do

- **Bulk collection**, explicitly deferred. Collection is one-shot and
  destructive, and 50 documents one at a time is not a workflow. Bulk creation
  produces work the current UI cannot comfortably finish, and that gap is
  accepted for now rather than unnoticed.
- **Bulk upload of documents.** Uploads stay per-document through the existing
  endpoint, after consent.
- **Retention of batch records.** They are operational, not audit, and should
  eventually be swept. Not in this pass, and noted so it is not forgotten.


## Build order

1. Migration: the two tables, with `RESTRICT` references and CHECKs on status.
2. CSV parsing and validation, with no endpoint — testable alone, and the part
   most likely to hold edge cases (BOM, CRLF, quoted commas, blank trailing
   lines, duplicate headers).
3. The batch service: persist, process one row, resume.
4. Endpoints, gated and rate limited.
5. The consent step.
6. ~~Sweep recovery for stranded batches.~~ Not possible without storing the manifest; resuming is a re-upload. A sweep may still *report* batches left pending, which is a different and smaller job.
7. UI, after the API is proven by test and by hand.


## Open risks

- **A resumed batch must not double-create.** The idempotency key makes this
  safe in principle; it needs a test that kills a batch mid-run and resumes it.
- **A CSV is untrusted input.** Parsing is the attack surface: quoted fields,
  embedded newlines, enormous single cells, and a header row that declares
  columns the parser does not expect. The byte cap and the row cap bound it, and
  the parser must never be asked to be clever about a malformed file.
- **Formula injection** is not a risk today because nothing is exported as CSV.
  It becomes one the moment a failure report is downloadable, and that is where
  it should be handled.


## Verified live

One manifest of three rows, uploaded through the portal by the receiving
company, on 2026-09-23.

| Line | Former employer | Outcome |
|------|-----------------|---------|
| 2 | verified | created, two documents, consent granted |
| 3 | verified | created, one document, consent granted |
| 4 | `pending_verification` | refused, `company_not_eligible` |

Batch `partially_failed`, 2 created, 1 failed. Three rows took four seconds,
which matches the ~5 round trips per row the asynchronous design was sized
against; fifty extrapolates to about a minute, comfortably inside a background
task and firmly outside what a request could hold.

Both hash chains verified. Idempotency keys were `<batch_id>:<row_number>` as
intended.

**Neither batch table held any personal data**, checked against the actual
contents of the uploaded file - every name, the address, and a bare `@` -
across every column of both tables. The audit entries record counts only.

One behaviour worth knowing came out of the test and is logged as D-5: an
employee reference that already exists for that address under that former
employer is reused, so the name in the manifest is ignored. That is the
no-enumeration-oracle rule working as designed, and it will surprise an
operator.
