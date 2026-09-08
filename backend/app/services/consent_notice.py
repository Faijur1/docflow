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


# Registry of every notice version ever published. Entries are append-only.
_RENDERERS = {
    "v1.0.0": _render_v1_0_0,
}

CURRENT_NOTICE_VERSION = "v1.0.0"
DEFAULT_LANGUAGE = "en"


def render_notice(ctx: NoticeContext, version: str = CURRENT_NOTICE_VERSION) -> str:
    """Render a consent notice for snapshotting into the consent record."""
    renderer = _RENDERERS.get(version)
    if renderer is None:
        # Fail closed: never fall back to a different version than requested,
        # or the stored text would not match the stored version.
        raise ValueError(f"Unknown consent notice version: {version}")
    return renderer(ctx)
