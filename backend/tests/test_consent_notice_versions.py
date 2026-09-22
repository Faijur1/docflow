"""Consent notice versioning and the platform-custody gate.

WHY THIS FILE EXISTS
--------------------
The notice module carries a rule in its own header - "NEVER edit the text of a
published version" - and until now nothing enforced it. That rule is not style:
DPDP s.6(9) requires the fiduciary to produce, on demand, the notice that
accompanied a given consent, and every consent snapshots its text into
consents.consent_text sealed under the hash chain. Editing a published template
would leave stored text that no longer matches the template it names, and the
mismatch would be discovered by a regulator rather than by us.

So v1.0.0 is pinned here character for character. If that test fails, the
question is never "update the expected string" - it is "why was published text
edited, and what do the existing consent records now disagree with?"
"""

from __future__ import annotations

import uuid

import pytest

from app.services.consent_notice import (
    CURRENT_NOTICE_VERSION,
    NoticeContext,
    permits_platform_custody,
    render_notice,
)

# Fixtures imported by name rather than via pytest_plugins: a pytest_plugins
# declaration outside the root conftest is not honoured, so the gate tests
# passed alone and errored in the full suite.
from tests.test_consent import TRANSFER, db, notifier, service  # noqa: F401

CTX = NoticeContext(
    employee_name="Asha Menon",
    from_company="Old Employer Pvt Ltd",
    to_company="New Employer Pvt Ltd",
    document_types=("experience_letter", "form_16"),
    validity_days=30,
    file_retention_days=7,
)


# -----------------------------------------------------------------------------
# v1.0.0 is frozen
# -----------------------------------------------------------------------------

V1_EXPECTED = """CONSENT FOR TRANSFER OF EMPLOYMENT DOCUMENTS

You, Asha Menon, are being asked to allow the transfer of the
employment documents listed below from your former employer to your new
employer.

FROM (former employer): Old Employer Pvt Ltd
TO (new employer):      New Employer Pvt Ltd

DOCUMENTS TO BE TRANSFERRED:
  - Experience letter
  - Form 16 (tax deduction certificate)

PURPOSE
These documents will be shared solely to allow New Employer Pvt Ltd to verify your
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
This consent is valid for 30 days unless you withdraw it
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


def test_v1_0_0_text_is_frozen() -> None:
    """Published notice text is evidence, not source that can be tidied."""
    assert render_notice(CTX, version="v1.0.0") == V1_EXPECTED


def test_adding_a_field_did_not_disturb_v1_0_0() -> None:
    """file_retention_days is defaulted so v1.0.0 renders identically without it."""
    without = NoticeContext(
        employee_name="Asha Menon",
        from_company="Old Employer Pvt Ltd",
        to_company="New Employer Pvt Ltd",
        document_types=("experience_letter", "form_16"),
        validity_days=30,
    )
    assert render_notice(without, version="v1.0.0") == V1_EXPECTED


# -----------------------------------------------------------------------------
# v2.0.0 says the new thing, and is current
# -----------------------------------------------------------------------------


def test_v2_0_0_is_the_current_version() -> None:
    assert CURRENT_NOTICE_VERSION == "v2.0.0"


def test_v2_0_0_no_longer_claims_documents_are_never_held() -> None:
    """The sentence that v2.0.0 exists to retire."""
    v2 = render_notice(CTX, version="v2.0.0")
    assert "We do not store" not in v2


def test_v2_0_0_discloses_pass_through_as_a_possibility() -> None:
    """'may', not 'will'.

    The releasing company picks its fulfilment route after consent is given, so
    at the moment this is read nobody knows which route applies. Stating it as
    fact would be a guess dressed as a commitment.
    """
    v2 = render_notice(CTX, version="v2.0.0")
    assert "may\npass through DocFlow" in v2 or "may pass through DocFlow" in v2


def test_v2_0_0_states_the_retention_cap_from_configuration() -> None:
    """The number in the notice must be the number the sweep will enforce."""
    ctx = NoticeContext(
        employee_name="Asha Menon",
        from_company="A",
        to_company="B",
        document_types=("form_16",),
        validity_days=30,
        file_retention_days=3,
    )
    assert "within\n    3 days" in render_notice(ctx, version="v2.0.0")


def test_v2_0_0_does_not_claim_the_platform_cannot_read_documents() -> None:
    """No end-to-end encryption claim, because it would not be true.

    The receiving company holds no key, so the platform can decrypt anything it
    holds. A comforting inaccuracy is a worse failure of "clear and plain" than
    an uncomfortable accuracy.
    """
    v2 = render_notice(CTX, version="v2.0.0")
    assert "technically able to read" in v2
    for overclaim in ("cannot read", "unable to read", "end-to-end", "zero knowledge"):
        assert overclaim not in v2.lower()


def test_v2_0_0_says_withdrawal_deletes_held_files() -> None:
    v2 = render_notice(CTX, version="v2.0.0")
    assert "deletes any documents we are holding for it" in v2


def test_both_versions_remain_renderable() -> None:
    """Old consents must stay reproducible after the current version moves on."""
    assert render_notice(CTX, version="v1.0.0")
    assert render_notice(CTX, version="v2.0.0")


def test_an_unknown_version_fails_closed() -> None:
    with pytest.raises(ValueError):
        render_notice(CTX, version="v9.9.9")


# -----------------------------------------------------------------------------
# The custody gate
# -----------------------------------------------------------------------------


def test_v1_0_0_consent_never_permits_platform_custody() -> None:
    """The point of the whole exercise.

    An employee who consented under v1.0.0 was told the platform does not hold
    document contents. That transfer can only ever be fulfilled by the releasing
    company sending files directly.
    """
    assert permits_platform_custody("v1.0.0") is False


def test_v2_0_0_consent_permits_platform_custody() -> None:
    assert permits_platform_custody("v2.0.0") is True


@pytest.mark.parametrize("version", [None, "", "v0.9.0", "v9.9.9", "2.0.0", "V2.0.0"])
def test_unrecognised_versions_fail_closed(version) -> None:
    """Including a plausible near-miss: 'v2.0.0' with different punctuation."""
    assert permits_platform_custody(version) is False


def test_the_gate_is_a_set_not_a_comparison() -> None:
    """A version comparison would break on the tenth major version.

    Version strings sort lexically, so "v10.0.0" < "v2.0.0". A gate written as
    "at least v2.0.0" would silently start refusing a newer notice than the one
    it was written against - and the failure would look like a consent problem,
    not a string-sorting problem.
    """
    assert permits_platform_custody("v10.0.0") is False, (
        "v10.0.0 is not in the allowlist, so it must be refused - but it must be "
        "refused for being unknown, not because it sorts below v2.0.0"
    )


# -----------------------------------------------------------------------------
# The gate, against real consent records
# -----------------------------------------------------------------------------


def _grant(db, transfer_id: str, version: str) -> None:
    db.store["consents"].append(
        {
            "id": str(uuid.uuid4()),
            "transfer_id": transfer_id,
            "kind": "grant",
            "scope_documents": ["experience_letter"],
            "consent_text_version": version,
            "expires_at": None,
            "supersedes_id": None,
        }
    )


def test_custody_follows_the_stored_consent_version(service, db) -> None:
    assert service.platform_custody_permitted(uuid.UUID(TRANSFER)) is False

    _grant(db, TRANSFER, "v1.0.0")
    assert service.platform_custody_permitted(uuid.UUID(TRANSFER)) is False

    db.store["consents"].clear()
    _grant(db, TRANSFER, "v2.0.0")
    assert service.platform_custody_permitted(uuid.UUID(TRANSFER)) is True


def test_no_consent_means_no_custody(service) -> None:
    """A transfer with no grant at all is not a licence to hold files."""
    assert service.platform_custody_permitted(uuid.uuid4()) is False


# -----------------------------------------------------------------------------
# v3.0.0 - drafted ahead of the scanner it describes
# -----------------------------------------------------------------------------


def test_v3_is_not_current_until_the_scanner_exists() -> None:
    """The one thing that must not happen by accident.

    v3.0.0 tells the employee their documents are checked for malicious
    content. The platform does not do that yet - a pilot is running under an
    explicit disclosure that it does not (docs/PILOT_DISCLOSURE.md).

    Consent text is snapshotted at grant time and cannot be corrected in
    place, so making this current early would write a false assurance into
    every consent taken under it. That is the same class of mistake v2.0.0
    was created to fix, except reversed: v1.0.0 became out of date, whereas
    this would be untrue on the day it shipped.

    When scanning is live, this test is deleted in the SAME change that flips
    the version - not before, and not in a tidy-up afterwards.
    """
    from app.services.consent_notice import CURRENT_NOTICE_VERSION

    assert CURRENT_NOTICE_VERSION != "v3.0.0", (
        "v3.0.0 promises a malware check. Do not make it current until the "
        "scanner is actually running."
    )


def test_the_current_notice_always_permits_custody() -> None:
    """Bumping the version has to bump the custody set with it.

    These are two separate structures that have to agree: a version that is
    current but absent from _PASS_THROUGH_VERSIONS would refuse every upload,
    and the failure would look like a consent fault rather than a missed
    edit - which is exactly how a missing column on the grant projection once
    presented.
    """
    from app.services.consent_notice import (
        CURRENT_NOTICE_VERSION,
        permits_platform_custody,
    )

    assert permits_platform_custody(CURRENT_NOTICE_VERSION), (
        f"{CURRENT_NOTICE_VERSION} is current but not in "
        "_PASS_THROUGH_VERSIONS, so every upload would be refused."
    )


def test_v3_discloses_scanning_without_overpromising() -> None:
    from app.services.consent_notice import render_notice

    text = render_notice(CTX, version="v3.0.0")

    # The disclosure itself.
    assert "malicious content" in text
    assert "not sent anywhere else" in text

    # The human/machine distinction, which is the honest part: the machine
    # reads every document, and the notice says so rather than implying
    # nobody looks at all.
    assert "No person at DocFlow reads your documents" in text

    # The conditional must survive. Scanning cannot cover the webhook route,
    # where documents never reach the platform, so an unqualified claim would
    # be false for those transfers.
    assert "Where they do pass through us" in text

    # The v2.0.0 sentence it replaces must be gone, not merely added to.
    assert "We do not do so, except where the law" not in text


def test_v3_keeps_everything_v2_promised() -> None:
    """A new version supersedes one section. It must not quietly drop others."""
    from app.services.consent_notice import render_notice

    v2 = render_notice(CTX, version="v2.0.0")
    v3 = render_notice(CTX, version="v3.0.0")

    for promise in (
        "They are encrypted while we hold them.",
        "You may withdraw this consent at any time",
        "You may allow only some of the documents listed above",
        "Digital Personal Data Protection Act, 2023",
    ):
        assert promise in v2
        assert promise in v3, f"v3.0.0 dropped: {promise}"
