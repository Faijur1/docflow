# Design note — Secure Document Transfer (browser upload)

Status: **draft, not built.** Notice text below needs review before any code.

Related: [`AUDIT_FINDINGS.md`](AUDIT_FINDINGS.md) (D-1 remains open and unaffected).

---

## The gap this closes

A transfer today is fulfilled by the releasing company's HR system receiving a
webhook and pushing files to the receiving company's `delivery_endpoint`. Both
sides need an integration.

A company without one **cannot complete a transfer at all**. It can be asked, the
employee can consent, and then nothing can happen. That is a functional hole, not
an inconvenience: the product does not work for a participant who has done
everything right.

This adds a second fulfilment path for exactly that case.

## Scope

**In**

- The releasing company uploads the approved documents from a browser, for one
  transfer that already has active consent.
- The platform holds the encrypted bytes only as long as the handover takes.
- The receiving company collects them — via its `delivery_endpoint` if it has
  one, or by downloading in the browser if it does not.
- Files are deleted on confirmed receipt, and unconditionally at a hard TTL.

**Explicitly out of scope** (each a separate decision, deliberately not smuggled
in here)

- **No employee copy.** No secure link, no employee-facing download. This is the
  single change that would turn a pass-through into a custodian, and it is not
  being made now.
- **No bulk processing.**
- **No direction-model change.** Only the receiving company may create a transfer
  request. The releasing company never initiates. This remains enforced in
  `create_transfer`, which always assigns the authenticated company to
  `to_company_id`.
- No change to consent, scope narrowing, withdrawal, or the audit chain.

---

## The consent-version gate

Notice `v1.0.0` tells the employee, in text that is snapshotted into every
consent record and sealed into the hash chain:

> *"DocFlow acts only as a secure bridge between the two employers. We do not
> store the contents of your documents."*

Holding bytes — even briefly — makes that false. `consents.consent_text` and
`consents.consent_text_version` pin the exact words each employee agreed to, so
this is enforceable rather than a matter of interpretation:

> **A transfer whose consent was granted under `v1.0.0` may NOT be fulfilled by
> upload. Webhook delivery only.** The upload endpoint must read
> `consent_text_version` from the active grant and refuse anything below
> `v2.0.0`.

Existing consents can never be migrated. The employee agreed to a description;
re-reading it later to mean something else is exactly what the hash chain exists
to prevent.

### Why the notice must say "may"

The fulfilment method is chosen **after** consent: the receiving company creates
the request, the employee consents, and only then does the releasing company
decide whether to use its webhook or the browser upload. At consent time nobody
knows which path will be used.

So the notice must disclose the possibility rather than the fact, and `v2.0.0`
becomes the current version for all new consents — including transfers that end
up going by webhook and never touch our storage. Slight over-disclosure is the
correct trade: the alternative is asking the employee to consent to a method
that has not been chosen yet.

---

## DRAFT — consent notice v2.0.0

Only the platform-retention section changes. Everything else is character-for-
character `v1.0.0`, so the review is a diff rather than a fresh read.

The changed section reads:

```
WHAT THIS PLATFORM DOES AND DOES NOT KEEP
DocFlow acts as a secure bridge between the two employers. We keep a record of
this consent, the details of the transfer, and an audit log, so that both you
and the employers have proof of what was shared and when.

Depending on how {from_company} chooses to send them, your documents may pass
through DocFlow on the way to {to_company}. Where they do:

  - They are encrypted while we hold them.
  - They are deleted as soon as {to_company} has received them.
  - If the transfer is not completed, they are deleted in any case within
    {file_retention_days} days.
  - They are never used for any other purpose, and are never made available to
    anyone other than {to_company}.

While a document is passing through, our systems are technically able to read
it, because we have to hand it on. We do not do so, except where the law
requires it of us.
```

Three notes for the reviewer:

1. **"technically able to read it"** is deliberate. End-to-end encryption is not
   achievable here — the receiving company holds no key — so any claim that we
   cannot read the files would be untrue. DPDP s.5 requires the notice to be
   clear and plain; a comforting inaccuracy fails that test more seriously than
   an uncomfortable fact.
2. **`{file_retention_days}`** must be a real, enforced number, not a promise.
   See "Retention" below.
3. The withdrawal wording in `v1.0.0` — *"cannot recall documents already
   delivered"* — remains correct and unchanged. Withdrawal before delivery must
   also delete any bytes already uploaded; that is behaviour, not text.

---

## Upload is constrained to the consented scope

The releasing company may upload **only** the document types in the active
grant's `scope_documents` — not what was originally requested, and not anything
else. An employee who approved two of three documents must not have the third
carried by an interface that forgot.

This is not new logic. `record_receipts` already enforces exactly this:

```python
if receipt.document_type not in authorised:
    logger.error("Receipt for unauthorised document type on transfer %s", transfer_id)
    raise DocumentScopeError()
```

The upload endpoint reuses that check, at the point of issuing an upload URL
**and** again at finalisation. Two enforcement points because the first is a
convenience and the second is the boundary.

**UI:** the upload screen lists the consented document types explicitly, one
slot per type, each showing its state (awaited / uploaded / delivered). There is
no free-form "add a file" control, because there is no such thing as a file
outside the consented set. A company should not be able to make this mistake,
rather than being told off for making it.

---

## Architecture

**Transport.** Browser → short-lived presigned URL → object storage, **direct**.
Bytes never pass through the API process. `DocumentReceiptInput` already permits
100 MB; proxying that through FastAPI on a 512 MB instance would fail under
concurrency, and this codebase has already been bitten once by concurrency in
the request path.

Presigned URLs: short expiry, size cap, content-type allowlist, one per
(transfer, document_type).

**Storage.** A private bucket. Note this is a **new access-control surface**: the
RLS lockdown covers tables, not buckets. Bucket policy needs its own
deny-by-default posture and its own verification, not an assumption that the
database posture extends to it.

**Encryption.** Envelope encryption with a per-transfer data key, so a bucket
compromise alone does not yield plaintext. The platform can decrypt — stated
plainly in the notice rather than implied away.

**Content validation.** PDF-only allowlist enforced by magic bytes, not by
extension or by the client's `Content-Type`. Size caps. Without this the platform
becomes a business-to-business malware channel carrying an audit trail that
proves it delivered the payload.

Malware scanning is the correct answer and is listed as an open question below,
because it has a cost and a dependency.

**Checksums — an unplanned improvement.** The platform can compute SHA-256 on
upload and again on delivery, so both halves of the existing sender/receiver
reconciliation become automatic. The hand-entered checksum field in the current
receipts UI disappears, and the comparison gets stronger because neither party
types it.

**Retention.** Two independent mechanisms, because one that depends on the happy
path is not a retention policy:

1. Delete on confirmed receipt.
2. An unconditional TTL purge, following the existing `purge_consent_tokens`
   pattern in `jobs/sweeps.py` — already scheduled, already audited.

Plus: **withdrawal of consent deletes any uploaded bytes immediately**, before
the TTL. Withdrawal already stops transfers that have not completed; this extends
that to the files.

**Audit.** Every upload, delivery, download and deletion is an audit event with
`actor_id`, matching the existing model. Metadata only — never a filename that
could carry personal data, never content.

---

## Failure modes

| Situation | Behaviour |
|---|---|
| Consent is `v1.0.0` | Upload refused; webhook path only. Explained in the UI, not a bare error |
| Consent withdrawn after upload, before delivery | Bytes deleted immediately; transfer stops |
| Consent expires mid-transfer | Same as withdrawal |
| Receiving company never collects | TTL purge deletes bytes; transfer fails with a clear code; the metadata record survives |
| Upload of a non-consented document type | Refused at URL issue and again at finalisation |
| Checksum mismatch on delivery | Existing `mismatched` state; bytes retained until TTL so it can be retried, then purged |
| Storage unavailable | Upload fails cleanly; no partial transfer state |

---

## Decisions taken

1. **`file_retention_days` = 7.** The hard cap stated in the notice. Deletion on
   confirmed receipt is immediate; this is the backstop for a transfer nobody
   collects.
2. **PDF magic-byte validation in v1. Full malware/AV scanning is a fast follow.**
   See the launch blocker below.
3. **Webhook always wins.** A company with both a `delivery_endpoint` and browser
   access is delivered to by webhook automatically; no choice is offered. Browser
   download exists only for a receiving company with no endpoint. One less
   decision at the moment of handover, and consistent with existing integrations.
4. **Notice v2.0.0 becomes current for everyone**, including webhook-only
   customers whose employees will read pass-through wording describing something
   that will not happen to their transfer. Accepted: the method is chosen after
   consent, so the alternative is consent to an undecided method.

### LAUNCH BLOCKER — malware scanning

**v1 ships with PDF magic-byte validation only. AV scanning must be in place
before real companies use this in production.**

Magic-byte validation establishes that a file claims to be a PDF. It says
nothing about whether that PDF is hostile. Without scanning, DocFlow is a
business-to-business file delivery channel that carries whatever it is handed,
between parties who trust it precisely because it sits in the middle — and it
writes an audit record proving it made the delivery.

This is acceptable for building and for internal testing. It is not acceptable
the first time a real releasing company uploads a real file for a real
receiving company. Treat it as a gate on production use, not as a backlog item.

**Piece 7 raises this risk rather than adding to it.** Until the UIs exist, the
only way to put a file into custody is an API key minted from the command line,
held by someone who knows what they are doing. The upload UI replaces that with
a file picker available to any signed-in company user, and the download UI puts
the result one click away in a browser - the two ends of the exact path a
malicious file would take. Nothing about the threat changes; the number of
people who can walk it, and the software that opens the result, both change a
lot. Scanning should land with or immediately after Piece 7, not after the
first real transfer.

---

## Rough shape of the work

Larger than "add an upload button", mostly in the parts that are not the upload:

- Notice v2.0.0 + the version gate
- Bucket, policy, presigned issue/finalise endpoints
- Envelope encryption + key handling
- Content validation
- Sender upload UI (scope-constrained)
- Receiver download UI
- Delivery to `delivery_endpoint` when present
- Deletion on receipt, on withdrawal, and by TTL sweep
- Audit events for each new action
- Tests, including the v1.0.0 refusal and the scope constraint

Sequence: notice and gate first (they are the legal boundary), then storage and
encryption, then the two UIs, then deletion paths, then delivery integration.
