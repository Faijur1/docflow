"""CHECK constraints from the migrations, enforced in the test stubs.

WHY THIS EXISTS
---------------
A stub that accepts any dict lets code write rows the real database would
reject. That gap hid a live bug for four build steps: seven audit_log writes
supplied no actor_id, violating audit_log_actor_identified. Every test passed,
because the stub did not care - and the failure only surfaced against a real
PostgreSQL instance, where AuditService swallowed the error by design and the
audit trail silently lost most of its entries.

So the stubs now validate every insert and update against the same constraints
the schema declares. A row the database would refuse raises CheckViolation here,
and the test fails where the bug is written rather than in staging.

WHEN YOU ADD A CONSTRAINT TO A MIGRATION, ADD IT HERE TOO. These rules are a
mirror, and a mirror that drifts is worse than no mirror at all - the migration
file is always the source of truth.
"""

from __future__ import annotations

import json
import re
from typing import Any

# Values a trigger fills in, so a stub insert legitimately arrives without them.
_TRIGGER_SUPPLIED = {"prev_hash", "record_hash", "seq"}


class CheckViolation(Exception):
    """Raised when a row would violate a CHECK constraint (SQLSTATE 23514)."""


# Every violation is recorded here as well as raised, because raising alone is
# not enough: AuditService deliberately swallows write failures so that a broken
# audit backend cannot block consent. That is correct in production and blinding
# in tests - it is exactly how the missing-actor_id bug survived four build
# steps. A conftest fixture fails any test that leaves this list non-empty, so a
# swallowed violation still breaks the build.
VIOLATIONS: list[str] = []


def _fail(constraint: str, detail: str = "") -> None:
    message = (
        f'new row violates check constraint "{constraint}"'
        + (f" - {detail}" if detail else "")
    )
    VIOLATIONS.append(message)
    raise CheckViolation(message)


def _matches(value: Any, pattern: str) -> bool:
    return isinstance(value, str) and re.match(pattern, value) is not None


def _len_between(value: Any, low: int, high: int) -> bool:
    return isinstance(value, str) and low <= len(value) <= high


# -----------------------------------------------------------------------------
# Per-table rules, mirroring the migrations
# -----------------------------------------------------------------------------


def _check_audit_log(row: dict) -> None:
    # 0006: audit_log_actor_identified - the constraint the live bug violated.
    if row.get("actor_type") != "system" and row.get("actor_id") is None:
        _fail(
            "audit_log_actor_identified",
            f"actor_type={row.get('actor_type')!r} requires an actor_id "
            f"(action={row.get('action')!r})",
        )
    if not _matches(row.get("action"), r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$"):
        _fail("audit_log_action_format", f"action={row.get('action')!r}")
    if not _matches(row.get("entity_type"), r"^[a-z][a-z0-9_]*$"):
        _fail("audit_log_entity_type_format", f"entity_type={row.get('entity_type')!r}")
    if row.get("outcome", "success") not in ("success", "failure", "denied"):
        _fail("audit_log_outcome_allowed", f"outcome={row.get('outcome')!r}")

    metadata = row.get("metadata", {})
    if not isinstance(metadata, dict):
        _fail("audit_log_metadata_is_object")
    if len(json.dumps(metadata, default=str)) > 8192:
        _fail("audit_log_metadata_size")

    ua = row.get("user_agent")
    if ua is not None and len(ua) > 512:
        _fail("audit_log_user_agent_len")


def _check_consents(row: dict) -> None:
    scope = row.get("scope_documents")
    if not isinstance(scope, list) or not 1 <= len(scope) <= 20:
        _fail("consents_scope_non_empty")
    if any(d is None for d in scope):
        _fail("consents_scope_no_nulls")
    if not _matches(row.get("consent_text_version"), r"^v[0-9]+\.[0-9]+\.[0-9]+$"):
        _fail("consents_text_version_format")
    if not _len_between(row.get("consent_text"), 20, 20000):
        _fail("consents_text_present")
    if not _matches(row.get("consent_language", "en"), r"^[a-z]{2}(-[A-Za-z0-9]{2,8})?$"):
        _fail("consents_language_format")
    # (kind = 'withdrawal') = (supersedes_id IS NOT NULL)
    if (row.get("kind") == "withdrawal") != (row.get("supersedes_id") is not None):
        _fail("consents_supersedes_consistency")


def _check_transfers(row: dict) -> None:
    if (
        row.get("from_company_id")
        and row.get("from_company_id") == row.get("to_company_id")
    ):
        _fail("transfers_distinct_companies")
    docs = row.get("requested_documents")
    if docs is not None and (not isinstance(docs, list) or not 1 <= len(docs) <= 20):
        _fail("transfers_documents_non_empty")
    metadata = row.get("metadata", {})
    if not isinstance(metadata, dict):
        _fail("transfers_metadata_is_object")
    # failure detail belongs only on failures
    if row.get("status") != "failed" and (
        row.get("failure_code") is not None or row.get("failure_detail") is not None
    ):
        _fail("transfers_failure_consistency", f"status={row.get('status')!r}")
    key = row.get("idempotency_key")
    if key is not None and not 8 <= len(key) <= 128:
        _fail("transfers_idempotency_key_len")


def _check_companies(row: dict) -> None:
    if not _len_between(row.get("legal_name"), 2, 250):
        _fail("companies_legal_name_len")
    email = row.get("contact_email")
    if not _matches(email, r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$"):
        _fail("companies_contact_email_format")
    if email != email.lower():
        _fail("companies_contact_email_lowercase")
    # (status = 'verified') = (verified_at IS NOT NULL)
    if (row.get("status") == "verified") != (row.get("verified_at") is not None):
        _fail("companies_verified_consistency", f"status={row.get('status')!r}")


def _check_employees_ref(row: dict) -> None:
    if row.get("redacted_at") is not None:
        # 0010: a redacted row must actually be redacted
        if (
            row.get("full_name") != "[erased]"
            or not str(row.get("email", "")).endswith("@erased.invalid")
            or row.get("phone") is not None
            or row.get("phone_hash") is not None
            or row.get("employee_code") is not None
        ):
            _fail("employees_ref_redaction_is_complete")
        return

    if not _len_between(row.get("full_name"), 1, 200):
        _fail("employees_ref_full_name_len")
    email = row.get("email")
    if not _matches(email, r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$"):
        _fail("employees_ref_email_format")
    if email != email.lower():
        _fail("employees_ref_email_lowercase")
    if not _matches(row.get("email_hash"), r"^[a-f0-9]{64}$"):
        _fail("employees_ref_email_hash_format")
    phone, phone_hash = row.get("phone"), row.get("phone_hash")
    if phone is not None and not _matches(phone, r"^\+[1-9][0-9]{7,14}$"):
        _fail("employees_ref_phone_format")
    if (phone is None) != (phone_hash is None):
        _fail("employees_ref_phone_hash_paired")


def _check_company_api_keys(row: dict) -> None:
    if not _len_between(row.get("name"), 1, 100):
        _fail("company_api_keys_name_len")
    if not _matches(row.get("key_prefix"), r"^dfk_(live|test)_[A-Za-z0-9]{8}$"):
        _fail("company_api_keys_prefix_format")
    if not _matches(row.get("key_hash"), r"^\$(2[aby]|argon2i?d?)\$"):
        _fail("company_api_keys_hash_format")


def _check_consent_tokens(row: dict) -> None:
    if not _matches(row.get("token_hash"), r"^[a-f0-9]{64}$"):
        _fail("consent_tokens_token_hash_format")
    otp_hash = row.get("otp_hash")
    if otp_hash is not None:
        if not _matches(otp_hash, r"^[a-f0-9]{64}$"):
            _fail("consent_tokens_otp_hash_format")
        if row.get("otp_channel") is None or row.get("otp_expires_at") is None:
            _fail("consent_tokens_otp_complete")
    if row.get("consumed_at") is not None and row.get("invalidated_at") is not None:
        _fail("consent_tokens_terminal_state_exclusive")


def _check_transfer_documents(row: dict) -> None:
    for side in ("sender", "receiver"):
        checksum = row.get(f"{side}_checksum")
        if checksum is not None and not _matches(checksum, r"^[a-f0-9]{64}$"):
            _fail(f"transfer_documents_{side}_checksum_format")
        size = row.get(f"{side}_size_bytes")
        if size is not None and not 0 < size <= 104857600:
            _fail(f"transfer_documents_{side}_size_sane")


def _check_company_users(row: dict) -> None:
    email = row.get("email")
    if not _matches(email, r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$"):
        _fail("company_users_email_format")
    if email != email.lower():
        _fail("company_users_email_lowercase")
    if not _len_between(row.get("full_name"), 1, 200):
        _fail("company_users_full_name_len")
    if not _matches(row.get("password_hash"), r"^\$(2[aby]|argon2i?d?)\$"):
        _fail("company_users_password_hash_format")
    attempts = row.get("failed_attempts", 0)
    if attempts is not None and not 0 <= attempts <= 100:
        _fail("company_users_failed_attempts_sane")


def _check_platform_admins(row: dict) -> None:
    email = row.get("email")
    if not _matches(email, r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$"):
        _fail("platform_admins_email_format")
    if email != email.lower():
        _fail("platform_admins_email_lowercase")
    if not _len_between(row.get("full_name"), 1, 200):
        _fail("platform_admins_full_name_len")
    if not _matches(row.get("password_hash"), r"^\$(2[aby]|argon2i?d?)\$"):
        _fail("platform_admins_password_hash_format")


def _check_verification_decisions(row: dict) -> None:
    decision = row.get("decision")
    if decision not in ("approved", "rejected", "suspended", "reinstated"):
        _fail("cvd_decision_allowed", f"decision={decision!r}")
    # A refusal that cannot be explained is not reviewable.
    if decision in ("rejected", "suspended"):
        reason = row.get("reason")
        if not reason or not 10 <= len(reason) <= 1000:
            _fail("cvd_reason_required_on_refusal", f"decision={decision!r}")
    if not isinstance(row.get("evidence", {}), dict):
        _fail("cvd_evidence_is_object")


def _check_password_reset_tokens(row: dict) -> None:
    if not _matches(row.get("token_hash"), r"^[a-f0-9]{64}$"):
        _fail("prt_token_hash_format")
    # Exactly one subject: never both, never neither.
    subjects = [row.get("company_user_id"), row.get("platform_admin_id")]
    if sum(1 for s in subjects if s) != 1:
        _fail("prt_exactly_one_subject")
    if row.get("consumed_at") and row.get("invalidated_at"):
        _fail("prt_terminal_state_exclusive")
    ua = row.get("requested_user_agent")
    if ua is not None and len(ua) > 512:
        _fail("prt_user_agent_len")


def _check_transfer_batches(row: dict) -> None:
    """Mirrors 0017. The status must agree with the counts, not merely claim.

    Arithmetic that contradicts itself is how a resumable job fails, so these
    are the constraints worth having in the stub: a double-counted resume
    trips them here rather than in production.
    """
    if not _matches(row.get("content_hash"), r"^[a-f0-9]{64}$"):
        _fail("transfer_batches_content_hash_format")

    count = row.get("row_count")
    if count is None or count <= 0 or count > 1000:
        _fail("transfer_batches_row_count_sane", f"row_count={count!r}")

    created = row.get("created_count") or 0
    failed = row.get("failed_count") or 0
    if created < 0 or failed < 0:
        _fail("transfer_batches_counts_non_negative")
    if count is not None and created + failed > count:
        _fail(
            "transfer_batches_counts_within_row_count",
            f"{created}+{failed} > {count}",
        )

    status = row.get("status", "pending")
    started, finished = row.get("started_at"), row.get("finished_at")

    if finished is not None and started is None:
        _fail("transfer_batches_finished_after_started")
    if status not in ("pending", "processing") and finished is None:
        _fail("transfer_batches_terminal_is_finished", f"status={status!r}")
    if status == "completed" and failed != 0:
        _fail("transfer_batches_completed_has_no_failures")
    if status == "failed" and created != 0:
        _fail("transfer_batches_failed_created_nothing")
    if status == "partially_failed" and not (created > 0 and failed > 0):
        _fail("transfer_batches_partial_has_both")


def _check_transfer_batch_rows(row: dict) -> None:
    """Mirrors 0017. A row's status and its columns must agree.

    The last one is the invariant a broken resume violates first: a row cannot
    both have failed and have created a transfer.
    """
    number = row.get("row_number")
    if number is None or number <= 0:
        _fail("transfer_batch_rows_row_number_positive", f"row_number={number!r}")

    code, detail = row.get("error_code"), row.get("error_detail")
    if code is not None and len(str(code)) > 64:
        _fail("transfer_batch_rows_error_code_len")
    if detail is not None and len(str(detail)) > 500:
        _fail("transfer_batch_rows_error_detail_len", f"{len(str(detail))} chars")

    status = row.get("status", "pending")
    if status == "created" and row.get("transfer_id") is None:
        _fail("transfer_batch_rows_created_has_transfer")
    if status == "failed" and code is None:
        _fail("transfer_batch_rows_failed_has_reason")
    if status == "failed" and row.get("transfer_id") is not None:
        _fail("transfer_batch_rows_failed_created_nothing")



def _check_company_user_invites(row: dict) -> None:
    """Mirrors 0020 and 0022.

    These are here because their absence cost a live failure. The service
    consumed an invite by setting consumed_at while nulling password_hash, and
    the real database refused it on a CHECK requiring a consumed invite to
    still hold a password - two of our own rules contradicting each other. No
    test noticed, because the stub applied no constraints to this table at all
    and happily accepted the update.
    """
    email = str(row.get("email", ""))
    if email and email != email.lower():
        _fail("company_user_invites_email_lowercase", f"email={email!r}")
    if not _matches(row.get("token_hash"), r"^[a-f0-9]{64}$"):
        _fail("company_user_invites_token_hash_format")

    password_hash = row.get("password_hash")
    if password_hash is not None and not str(password_hash).startswith("$"):
        _fail("company_user_invites_password_hash_format", "not a digest")

    otp_hash = row.get("otp_hash")
    if otp_hash is not None and not _matches(otp_hash, r"^[a-f0-9]{64}$"):
        _fail("company_user_invites_otp_hash_format")
    if otp_hash is not None and row.get("otp_expires_at") is None:
        _fail("company_user_invites_otp_complete")

    # 0022: checked against the FACT a password was set, not against the hash,
    # which acceptance discards.
    if otp_hash is not None and row.get("password_set_at") is None:
        _fail("company_user_invites_otp_after_password")
    if row.get("consumed_at") is not None and row.get("password_set_at") is None:
        _fail("company_user_invites_consumed_after_password")

    for field, limit in (("otp_attempts", 100), ("otp_sends", 100)):
        value = row.get(field) or 0
        if value < 0 or value > limit:
            _fail(f"company_user_invites_{field.split('_')[1]}_sane")



def _check_company_locations(row: dict) -> None:
    """Mirrors 0019.

    Added after company_user_invites shipped a contradiction that no test
    could see, because the stub modelled none of its constraints. The rule
    taken from that: a table's CHECKs belong here in the change that creates
    the table, or its tests are asserting against a database that does not
    exist.

    The blank-name rule is the one worth having. A whitespace-only name passes
    a length check and renders as an empty row that cannot be told apart from
    another - and routing matches on this value.
    """
    name = row.get("name")
    if name is None or not (1 <= len(str(name)) <= 120):
        _fail("company_locations_name_len", f"length={len(str(name or ''))}")
    if name is not None and not str(name).strip():
        _fail("company_locations_name_not_blank")

    code = row.get("code")
    if code is not None and not (1 <= len(str(code).strip()) <= 32):
        _fail("company_locations_code_len", f"code={code!r}")



def _check_company_domain_verifications(row: dict) -> None:
    """Mirrors 0023.

    Written in the same change as the table, which is the rule adopted after
    company_user_invites shipped a contradiction the stub could not see.
    """
    if not _matches(row.get("otp_hash"), r"^[a-f0-9]{64}$"):
        _fail("company_domain_verifications_otp_hash_format")

    domain = row.get("domain")
    if not domain or "." not in str(domain) or str(domain) != str(domain).lower():
        _fail("company_domain_verifications_domain_format", f"domain={domain!r}")

    sent_to = str(row.get("sent_to", ""))
    if sent_to != sent_to.lower():
        _fail("company_domain_verifications_sent_to_lowercase")

    attempts = row.get("attempts") or 0
    if attempts < 0 or attempts > 100:
        _fail("company_domain_verifications_attempts_sane")

    # A code cannot be both accepted and killed.
    if row.get("verified_at") is not None and row.get("invalidated_at") is not None:
        _fail("company_domain_verifications_one_outcome")



def _check_transfer_assignments(row: dict) -> None:
    """Mirrors 0024.

    Written in the same change as the table, which is the rule adopted after
    company_user_invites shipped a contradiction the stub could not see.

    The composite foreign keys (claimant and releaser must belong to the
    company whose queue it is) are not CHECKs and are not enforced here - the
    stub models no cross-table references. Tests assert that property through
    the service instead, which is where it would actually be violated.
    """
    claimed_at = row.get("claimed_at")
    released_at = row.get("released_at")

    if released_at is not None and claimed_at is not None:
        if str(released_at) < str(claimed_at):
            _fail("transfer_assignments_released_after_claim")

    if released_at is None and row.get("released_by") is not None:
        _fail("transfer_assignments_releaser_only_when_released")

    if released_at is None and row.get("release_reason") is not None:
        _fail("transfer_assignments_reason_only_when_released")

    reason = row.get("release_reason")
    if reason is not None and len(str(reason)) > 200:
        _fail("transfer_assignments_reason_len")

    # NOT NULL, and the reason the route refuses an API key.
    if not row.get("claimed_by"):
        _fail("transfer_assignments.claimed_by NOT NULL")


_RULES = {
    "password_reset_tokens": _check_password_reset_tokens,
    "company_users": _check_company_users,
    "platform_admins": _check_platform_admins,
    "company_verification_decisions": _check_verification_decisions,
    "audit_log": _check_audit_log,
    "consents": _check_consents,
    "transfers": _check_transfers,
    "companies": _check_companies,
    "employees_ref": _check_employees_ref,
    "company_api_keys": _check_company_api_keys,
    "consent_tokens": _check_consent_tokens,
    "transfer_documents": _check_transfer_documents,
    "transfer_batches": _check_transfer_batches,
    "transfer_batch_rows": _check_transfer_batch_rows,
    "company_user_invites": _check_company_user_invites,
    "company_locations": _check_company_locations,
    "company_domain_verifications": _check_company_domain_verifications,
    "transfer_assignments": _check_transfer_assignments,
}


def enforce(table: str, row: dict) -> None:
    """Validate a complete row against its table's CHECK constraints.

    Call on INSERT with the row, and on UPDATE with the merged result - a
    constraint applies to the row after the write, not to the changed columns.
    Rows assembled by test fixtures rather than by application code may omit
    trigger-supplied columns; those are not checked.
    """
    rule = _RULES.get(table)
    if rule is None:
        return
    rule({k: v for k, v in row.items() if k not in _TRIGGER_SUPPLIED})
