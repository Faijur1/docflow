"""Versioned consent notice templates.

LEGAL BASIS
-----------
DPDP Act 2023 s.5 requires that a data principal be given a notice that is
clear, plain, and specific about what personal data is processed, for what
purpose, and how to withdraw consent or complain. s.6(9) requires the fiduciary
to be able to produce, on demand, the notice that accompanied a given consent.

That last requirement is why these templates are versioned and why the rendered
text is snapshotted into consents.consent_text at grant time. Reconstructing the
notice later from a template would prove nothing: the template may have changed.

RULE FOR CHANGES
----------------
NEVER edit the text of a published version. Add a new version and change
CURRENT_NOTICE_VERSION. Existing consent records reference the version that was
actually shown, and their stored text must keep matching it.
"""

from __future__ import annotations

from dataclasses import dataclass

# Human-readable labels for the document_type enum, for use in the notice. A
# notice that says 'form_16' is not "clear and plain" as the Act requires.
DOCUMENT_LABELS: dict[str, str] = {
    "experience_letter": "Experience letter",
    "relieving_letter": "Relieving letter",
    "salary_slip": "Salary slips",
    "form_16": "Form 16 (tax deduction certificate)",
    "pf_uan_details": "Provident Fund / UAN details",
    "offer_letter": "Offer letter",
}


@dataclass(frozen=True, slots=True)
class NoticeContext:
    """Everything a notice must state to be specific rather than blanket."""

    employee_name: str
    from_company: str
    to_company: str
    document_types: tuple[str, ...]
    validity_days: int
    # Only v2.0.0 and later state this. Defaulted so that adding it cannot
    # change what v1.0.0 renders - the stored text of every existing consent
    # must keep matching its template exactly.
    file_retention_days: int = 7


def _document_list(document_types: tuple[str, ...]) -> str:
    return "\n".join(
        f"  - {DOCUMENT_LABELS.get(doc, doc)}" for doc in document_types
    )


def _render_v1_0_0(ctx: NoticeContext) -> str:
    return f"""CONSENT FOR TRANSFER OF EMPLOYMENT DOCUMENTS

You, {ctx.employee_name}, are being asked to allow the transfer of the
employment documents listed below from your former employer to your new
employer.

FROM (former employer): {ctx.from_company}
TO (new employer):      {ctx.to_company}

DOCUMENTS TO BE TRANSFERRED:
{_document_list(ctx.document_types)}

PURPOSE
These documents will be shared solely to allow {ctx.to_company} to verify your
previous employment and complete your onboarding. They will not be used for any
other purpose.

WHAT THIS PLATFORM DOES AND DOES NOT KEEP
DocFlow acts only as a secure bridge between the two employers. We do not store
the contents of your documents. We retain a record of this consent, the details
of the transfer, and an audit log, so that both you and the employers have proof
of what was shared and when.

YOUR CHOICES
  - You may allow only some of the documents listed above, and refuse others.
  - You may refuse this request entirely. If you refuse, no documents are
    transferred and no further action is taken.
  - You may withdraw this consent at any time, without giving a reason. It is
    as easy to withdraw as it is to give. Withdrawing stops any transfer that
    has not already completed. It cannot recall documents already delivered.

VALIDITY
This consent is valid for {ctx.validity_days} days unless you withdraw it
sooner, or it is used to complete the transfer before then.

YOUR RIGHTS
Under the Digital Personal Data Protection Act, 2023, you have the right to
access information about your personal data, to seek correction or erasure of
it, to nominate another person to exercise your rights, and to raise a
grievance. To exercise any of these rights, or to complain, contact our Data
Protection Officer using the details on our website. If your grievance is not
resolved, you may complain to the Data Protection Board of India.

By confirming below with the one-time password sent to you, you consent to the
transfer of the documents you have selected.
"""


def _render_v2_0_0(ctx: NoticeContext) -> str:
    """As v1.0.0, with one section changed: what the platform may hold.

    v1.0.0 states "We do not store the contents of your documents". That stopped
    being true the moment the platform gained a browser upload path, and the
    sentence is snapshotted into every consent granted under it - so it cannot be
    corrected in place, only superseded.

    Two wordings here are deliberate and should not be softened:

    "may pass through" rather than "will". The releasing company chooses between
    its own integration and the upload path AFTER consent is given, so at the
    moment the employee reads this, nobody knows which route their documents will
    take. Stating it as fact would be a guess presented as a commitment.

    "technically able to read it". End-to-end encryption is not achievable in
    this design - the receiving company holds no key - so any claim that the
    platform cannot read a document in transit would be false. DPDP s.5 asks for
    a notice that is clear and plain; an inaccuracy that happens to be reassuring
    fails that worse than an accurate sentence nobody enjoys writing.
    """
    return f"""CONSENT FOR TRANSFER OF EMPLOYMENT DOCUMENTS

You, {ctx.employee_name}, are being asked to allow the transfer of the
employment documents listed below from your former employer to your new
employer.

FROM (former employer): {ctx.from_company}
TO (new employer):      {ctx.to_company}

DOCUMENTS TO BE TRANSFERRED:
{_document_list(ctx.document_types)}

PURPOSE
These documents will be shared solely to allow {ctx.to_company} to verify your
previous employment and complete your onboarding. They will not be used for any
other purpose.

WHAT THIS PLATFORM DOES AND DOES NOT KEEP
DocFlow acts as a secure bridge between the two employers. We keep a record of
this consent, the details of the transfer, and an audit log, so that both you
and the employers have proof of what was shared and when.

Depending on how {ctx.from_company} chooses to send them, your documents may
pass through DocFlow on the way to {ctx.to_company}. Where they do:

  - They are encrypted while we hold them.
  - They are deleted as soon as {ctx.to_company} has received them.
  - If the transfer is not completed, they are deleted in any case within
    {ctx.file_retention_days} days.
  - They are never used for any other purpose, and are never made available to
    anyone other than {ctx.to_company}.

While a document is passing through, our systems are technically able to read
it, because we have to hand it on. We do not do so, except where the law
requires it of us.

YOUR CHOICES
  - You may allow only some of the documents listed above, and refuse others.
  - You may refuse this request entirely. If you refuse, no documents are
    transferred and no further action is taken.
  - You may withdraw this consent at any time, without giving a reason. It is
    as easy to withdraw as it is to give. Withdrawing stops any transfer that
    has not already completed, and deletes any documents we are holding for it.
    It cannot recall documents already delivered.

VALIDITY
This consent is valid for {ctx.validity_days} days unless you withdraw it
sooner, or it is used to complete the transfer before then.

YOUR RIGHTS
Under the Digital Personal Data Protection Act, 2023, you have the right to
access information about your personal data, to seek correction or erasure of
it, to nominate another person to exercise your rights, and to raise a
grievance. To exercise any of these rights, or to complain, contact our Data
Protection Officer using the details on our website. If your grievance is not
resolved, you may complain to the Data Protection Board of India.

By confirming below with the one-time password sent to you, you consent to the
transfer of the documents you have selected.
"""


def _render_v3_0_0(ctx: NoticeContext) -> str:
    """As v2.0.0, with malware scanning disclosed. NOT YET CURRENT - see below.

    DRAFTED AHEAD OF THE SCANNER, AND MUST NOT GO CURRENT BEFORE IT
    ---------------------------------------------------------------
    This text states that documents are checked automatically for malicious
    content. That is not true today: the platform performs no such check, and
    a pilot is running under an explicitly recorded disclosure that it does
    not (docs/PILOT_DISCLOSURE.md).

    Making this version current before scanning exists would be the exact
    failure the versioning scheme was built to prevent - a promise snapshotted
    into every consent granted under it, unfixable in place, and this time
    wrong in the employee's favour rather than merely out of date. A test pins
    CURRENT_NOTICE_VERSION against it.

    WHY IT IS WRITTEN NOW
    ---------------------
    Scanning requires a notice change even when the scanner is self-hosted,
    because v2.0.0 says our systems do not read the document. An automated
    scan is our systems reading it. That makes the notice the long pole rather
    than the infrastructure, and the drafting is identical whenever the
    scanner lands. See docs/DESIGN_malware_scanning.md.

    TWO WORDINGS THAT SHOULD NOT BE SOFTENED
    ----------------------------------------
    "Where they do" carries forward the conditional from v2.0.0. Scanning can
    only ever cover documents that pass through the platform; on the webhook
    route they go straight to the receiving company and are never seen here. A
    flat "we check your documents" would be false for every such transfer.

    "No person at DocFlow reads your documents" is the honest distinction
    being drawn. The machine reads all of them. Saying so, and separating it
    from human access, is more accurate than either the old blanket denial or
    a vague claim of privacy.
    """
    return _render_v2_0_0(ctx).replace(
        """While a document is passing through, our systems are technically able to read
it, because we have to hand it on. We do not do so, except where the law
requires it of us.""",
        """While a document is passing through, our systems are technically able to read
it, because we have to hand it on. Where they do pass through us, we check them
automatically for viruses and other malicious content, and refuse anything we
find, so that what reaches your new employer is safe to open. That check is
done by our own systems and the document is not sent anywhere else for it.

No person at DocFlow reads your documents, and we do not use them for any other
purpose, except where the law requires it of us.""",
    )


# Registry of every notice version ever published. Entries are append-only.
_RENDERERS = {
    "v1.0.0": _render_v1_0_0,
    "v2.0.0": _render_v2_0_0,
    # Drafted, reviewed, and deliberately NOT current: it discloses a malware
    # check the platform does not yet perform. See _render_v3_0_0.
    "v3.0.0": _render_v3_0_0,
}

CURRENT_NOTICE_VERSION = "v2.0.0"
DEFAULT_LANGUAGE = "en"


# Notice versions whose text discloses that the platform may briefly hold the
# document bytes themselves.
#
# An explicit set, not a comparison against a minimum version. Version strings
# sort lexically, so "v10.0.0" < "v2.0.0" is true and a comparison would one day
# start silently refusing a NEWER notice than the one it was written for. This
# mirrors _RENDERERS: append-only, and unknown means no.
_PASS_THROUGH_VERSIONS = frozenset({"v2.0.0"})


def permits_platform_custody(version: str | None) -> bool:
    """May the platform hold document bytes for a consent granted under `version`?

    The question is not what the platform is capable of - it is what the employee
    was told. v1.0.0 says "We do not store the contents of your documents", and
    that sentence is snapshotted into consents.consent_text and sealed into the
    hash chain. A transfer consented under it can only ever be fulfilled by the
    releasing company sending files directly; routing those bytes through here
    would contradict the text the employee actually agreed to.

    Fails closed. An unrecognised or missing version is not consent to anything.
    """
    return version in _PASS_THROUGH_VERSIONS


def render_notice(ctx: NoticeContext, version: str = CURRENT_NOTICE_VERSION) -> str:
    """Render a consent notice for snapshotting into the consent record."""
    renderer = _RENDERERS.get(version)
    if renderer is None:
        # Fail closed: never fall back to a different version than requested,
        # or the stored text would not match the stored version.
        raise ValueError(f"Unknown consent notice version: {version}")
    return renderer(ctx)
