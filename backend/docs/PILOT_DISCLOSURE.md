# Pilot disclosure — document scanning

Status: **active for the closed pilot.** Temporary. Not a permanent position.

This records a risk DocFlow is knowingly carrying during the closed pilot, the
wording used to disclose it to participants, and the conditions under which it
stops applying.

Background and the alternatives considered: `DESIGN_malware_scanning.md`.


## The decision

DocFlow does not inspect document contents for malware. For the closed pilot it
will not, and participants are told so plainly rather than left to assume
otherwise.

This was chosen over the alternatives because self-hosted scanning does not fit
the current deployment (ClamAV needs roughly 1–1.3 GB against a 512 MB
instance), and every third-party scanner introduces an external processor that
the consent notice would have to name — a change with legal review attached, on
a path carrying employees' personal documents.

It is chosen **as an accepted risk, not as a control**, and the distinction
matters: nothing here reduces the risk, it only makes it visible.


## Why disclosure is doing real work here

A file arriving through DocFlow carries more implied safety than an email
attachment. It came through a consent-gated compliance platform, from a company
the recipient is already dealing with, about an employee they are onboarding.
Recipients will treat it as trustworthy unless told otherwise, and that implied
trust is something the platform creates.

So the disclosure is not boilerplate. It exists to remove an assumption the
product itself encourages.

What the platform does do, and what it does not:

- **Does** verify the file's format by reading its leading bytes, so only real
  PDF, PNG and JPEG files are accepted, regardless of filename or declared
  content type.
- **Does** encrypt documents while holding them and delete them once collected.
- **Does not** examine what is inside the file. A structurally valid PDF can
  still carry JavaScript, an embedded executable, or a malicious launch action.

Format validation is a floor, not a ceiling. It establishes what a file *is*,
never what it *intends*.


## Disclosure text for pilot participants

To appear in the pilot agreement or onboarding email, and to be acknowledged
before a participant sends or collects a document.

> **Document scanning during the pilot**
>
> DocFlow does not currently scan documents for viruses or malware.
>
> We check that each uploaded file really is a PDF, PNG or JPEG by inspecting
> its contents rather than trusting its name, and we encrypt every document
> while we hold it. We do not examine what is inside the file. A valid PDF can
> still contain harmful content.
>
> Documents therefore pass through DocFlow unscanned, and reach you exactly as
> the sending company uploaded them.
>
> Please treat documents collected from DocFlow with the same caution as any
> file received from outside your organisation: scan them with your own
> anti-virus tools before opening, and open them in an up-to-date PDF reader.
> Receiving a document through DocFlow does not mean it has been checked for
> malicious content.
>
> Automated malware scanning is planned. Until it is in place and announced,
> the above applies to every document sent through the platform.

Three things about this wording are deliberate:

**"does not currently scan"**, not "may not scan" or "cannot guarantee". A
hedge invites the reader to assume something probably happens. The sentence
has to be flatly negative to displace the assumption.

**"reach you exactly as the sending company uploaded them."** Says the same
thing from the recipient's side. Some readers take "unscanned" as a legal
formality; this makes the consequence concrete.

**Instructions, not just a warning.** "Scan them yourself before opening" is an
action. A disclosure that only states a risk transfers paperwork; one that
states the expected precaution transfers the actual task.


## What this does NOT change

**The employee consent notice stays at v2.0.0.** Option D adds no processing,
no new recipient, and no reading of content, so v2.0.0 remains accurate — it
never claimed documents are scanned. No new notice version is required for this
decision, and issuing one would be the wrong signal.

The drafted **v3.0.0 describes scanning and must not become current until the
scanner is actually running.** A test pins this
(`test_v3_is_not_current_until_the_scanner_exists`). Making it current early
would snapshot a false assurance into every consent granted under it, and
consent text cannot be corrected in place.


## Scope and expiry

This disclosure applies to the **closed pilot**: a known, small set of
participants who have acknowledged it directly.

It stops being adequate when any of these becomes true:

1. Companies can onboard without a person walking them through this.
2. A participant sends documents for someone who is not their own employee.
3. The pilot ends.

Self-service onboarding is the hard boundary. It is not possible to disclose an
accepted risk properly to a company that signed up through a form, and shipping
that while this is the posture would turn a recorded decision into a quiet one.


## Where this should be surfaced

Recorded here so the placement decision is not lost:

- **Pilot agreement / onboarding** — required, this is the primary disclosure.
- **The collect confirmation in the portal** — recommended, not yet built. That
  panel already warns the download is the only copy; it is the exact moment a
  recipient decides to open a file, and therefore the highest-value place for a
  single line pointing at this. It would need to state the limitation without
  implying DocFlow has checked anything.
- **The upload control** — not recommended. The sending company is not the
  party at risk, and a warning there dilutes the one that matters.
