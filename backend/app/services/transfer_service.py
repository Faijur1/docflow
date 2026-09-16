"""Transfer service: creation, lifecycle, and the connector handoff.

TENANT RULE
-----------
Every method that touches a transfer takes the authenticated company_id and
checks it against the transfer's two parties. A caller who is not a party gets
NotFoundError, never PermissionDeniedError - a 403 would confirm the transfer
exists.

CONSENT RULE
------------
A transfer cannot enter 'consented' or 'in_progress' without live consent. The
database enforces this with a trigger (migration 0005). This service checks it
too, before issuing a delivery grant - because by the time the database refuses,
we would already have minted a capability for documents nobody authorised.

PII RULE
--------
Employee names, emails, and phone numbers never appear in a log line. Log the
employee_ref_id.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from supabase import Client

from app.core.config import settings
from app.core.delivery_grant import issue_grant
from app.core.exceptions import ConsentRequiredError, DocFlowError, NotFoundError
from app.core.hashing import email_blind_index, phone_blind_index
from app.core.url_safety import UnsafeUrlError, resolve_safe_url
from app.schemas.transfer import (
    DocumentReceiptInput,
    EmployeeReferenceInput,
    TransferCreateRequest,
)
from app.services.audit_service import AuditService
from app.services.connectors import ConnectorError, HRSystemConnector, ReleaseInstruction

logger = logging.getLogger(__name__)


class TransferStateError(DocFlowError):
    status_code = 409
    message = "This transfer is not in a state that allows that action."


class NotATransferPartyError(DocFlowError):
    """Only the correct party may perform an action, and only they are told so."""

    status_code = 403
    message = "Your company cannot perform this action on this transfer."


class InvalidDeliveryEndpointError(DocFlowError):
    status_code = 400
    message = "The delivery endpoint is not a valid, reachable https address."


class CompanyNotEligibleError(DocFlowError):
    status_code = 400
    message = "That company is not able to participate in transfers."


class DocumentScopeError(DocFlowError):
    status_code = 400
    message = "That document is not covered by the employee's consent."


class TransferService:
    def __init__(
        self,
        db: Client,
        audit: AuditService,
        connector: HRSystemConnector,
    ) -> None:
        self._db = db
        self._audit = audit
        self._connector = connector

    # =========================================================================
    # Employee references
    # =========================================================================

    def find_or_create_employee_ref(
        self, *, source_company_id: UUID, employee: EmployeeReferenceInput
    ) -> dict:
        """Find or create the employee reference in the former employer's namespace.

        NO ENUMERATION ORACLE: this always succeeds and never reports whether
        the record already existed. If it returned 'found' versus 'created', any
        verified company could probe whether a given person worked somewhere -
        exactly the disclosure this platform exists to control.

        Matching is on the blind index, never on the plaintext address.
        """
        email_hash = email_blind_index(employee.email)

        existing = (
            self._db.table("employees_ref")
            .select("*")
            .eq("source_company_id", str(source_company_id))
            .eq("email_hash", email_hash)
            .limit(1)
            .execute()
        ).data

        if existing:
            return existing[0]

        row = {
            "full_name": employee.full_name,
            "email": employee.email,
            "email_hash": email_hash,
            "phone": employee.phone,
            "phone_hash": phone_blind_index(employee.phone) if employee.phone else None,
            "employee_code": employee.employee_code,
            "source_company_id": str(source_company_id),
            "employment_start": (
                employee.employment_start.isoformat()
                if employee.employment_start
                else None
            ),
            "employment_end": (
                employee.employment_end.isoformat() if employee.employment_end else None
            ),
        }

        result = self._db.table("employees_ref").insert(row).execute()
        created = result.data[0]

        # Identifier only - never the name or address.
        logger.info(
            "Created employee reference %s for company %s",
            created["id"],
            source_company_id,
        )
        return created

    # =========================================================================
    # Company directory
    # =========================================================================

    def lookup_companies(self, *, domain: str | None, name: str | None) -> list[dict]:
        """Find verified companies to address a transfer to.

        Only verified companies are listed, and only three fields. A directory
        that exposed contact details or identifiers would be a scraping target;
        one that listed unverified companies would let an attacker register a
        lookalike and receive transfers.
        """
        query = (
            self._db.table("companies")
            .select("id,legal_name,verified_domain")
            .eq("status", "verified")
        )

        if domain:
            query = query.eq("verified_domain", domain.lower().removeprefix("www."))
        elif name:
            # Prefix match only, with a minimum length, so the directory cannot
            # be walked with single-character queries.
            if len(name) < 3:
                return []
            query = query.ilike("legal_name", f"{name}%")
        else:
            return []

        return query.limit(20).execute().data

    # =========================================================================
    # Creation
    # =========================================================================

    def create_transfer(
        self,
        *,
        payload: TransferCreateRequest,
        requesting_company_id: UUID,
        actor_id: UUID | None = None,
        request_id: str | None = None,
    ) -> dict:
        """Create a transfer request.

        The authenticated company always becomes the RECEIVING company. There is
        no code path by which a caller can create a transfer that delivers to
        someone else.
        """
        if payload.from_company_id == requesting_company_id:
            raise CompanyNotEligibleError("A company cannot transfer to itself.")

        # BOTH parties must be verified, not just the one being asked.
        #
        # Only from_company was checked here, which meant an unverified company
        # could name itself as the recipient of someone's employment documents
        # and start the consent flow - verification being precisely the control
        # that decides who may receive them. The router now gates this too; the
        # check is repeated here because the service is reachable from jobs and
        # scripts that never pass through a router, and this is the function
        # that was demonstrably exploitable.
        requesting_company = self._get_company(requesting_company_id)
        if requesting_company["status"] != "verified":
            logger.warning(
                "Company %s in status %s attempted to create a transfer",
                requesting_company_id,
                requesting_company["status"],
            )
            raise CompanyNotEligibleError()

        from_company = self._get_company(payload.from_company_id)
        if from_company["status"] != "verified":
            # Same message whether the company is missing or merely unverified,
            # so the directory cannot be used to probe registration status.
            raise CompanyNotEligibleError()

        # Idempotency: replaying a request with the same key must return the
        # original transfer rather than creating a second one.
        if payload.idempotency_key:
            existing = (
                self._db.table("transfers")
                .select("*")
                .eq("to_company_id", str(requesting_company_id))
                .eq("idempotency_key", payload.idempotency_key)
                .limit(1)
                .execute()
            ).data
            if existing:
                logger.info(
                    "Idempotent replay returned existing transfer %s", existing[0]["id"]
                )
                return existing[0]

        # Validate the delivery endpoint now, at creation, rather than at start.
        # Failing here gives the caller a clear error while they are still in
        # the request; failing at start would strand a consented transfer.
        #
        # An absent endpoint is a supported choice, not a missing field: the
        # receiving company will collect the documents from the portal instead.
        if payload.delivery_endpoint is not None:
            self._validate_delivery_endpoint(payload.delivery_endpoint)

        employee = self.find_or_create_employee_ref(
            source_company_id=payload.from_company_id, employee=payload.employee
        )

        if len(payload.requested_documents) > settings.MAX_DOCUMENTS_PER_TRANSFER:
            raise DocumentScopeError(
                f"At most {settings.MAX_DOCUMENTS_PER_TRANSFER} document types "
                "may be requested in one transfer."
            )

        row = {
            "from_company_id": str(payload.from_company_id),
            "to_company_id": str(requesting_company_id),
            "employee_ref_id": employee["id"],
            "requested_documents": payload.requested_documents,
            "status": "requested",
            "idempotency_key": payload.idempotency_key,
            "initiated_by_type": "api_client",
            # Non-sensitive integration metadata only.
            "metadata": {"delivery_endpoint": payload.delivery_endpoint},
        }

        created = self._db.table("transfers").insert(row).execute().data[0]

        self._audit.record(
            actor_type="api_client",
            actor_id=actor_id,
            action="transfer.created",
            entity_type="transfer",
            entity_id=created["id"],
            company_id=requesting_company_id,
            transfer_id=created["id"],
            request_id=request_id,
            metadata={
                "from_company_id": str(payload.from_company_id),
                "requested_documents": payload.requested_documents,
            },
        )

        logger.info(
            "Created transfer %s from %s to %s",
            created["id"],
            payload.from_company_id,
            requesting_company_id,
        )
        return created

    # =========================================================================
    # Queries
    # =========================================================================

    def list_transfers(
        self,
        *,
        company_id: UUID,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict], int]:
        """List transfers this company is a party to, in either direction.

        The company filter is part of the query, not a post-filter in Python. A
        forgotten post-filter returns other tenants' rows; a filter in the query
        cannot be forgotten silently.
        """
        # Paginate in the QUERY, not in Python. Fetching every row and slicing
        # afterwards meant `total` was silently capped by PostgREST's maximum
        # response size, and memory grew with the size of the tenant.
        query = (
            self._db.table("transfers")
            .select("*", count="exact")
            .or_(
                f"from_company_id.eq.{company_id},to_company_id.eq.{company_id}"
            )
        )
        if status:
            query = query.eq("status", status)

        result = (
            query.order("created_at", desc=True)
            .range(offset, offset + limit - 1)
            .execute()
        )
        rows = result.data

        # Defence in depth: assert the tenant filter actually held. If the
        # query builder ever changes behaviour, this fails loudly rather than
        # leaking another company's transfers.
        for row in rows:
            if str(company_id) not in (row["from_company_id"], row["to_company_id"]):
                logger.error(
                    "Tenant filter failure in list_transfers for company %s", company_id
                )
                raise NotFoundError()

        # count="exact" gives the number of rows matching the filter, not just
        # the number returned on this page.
        total = getattr(result, "count", None)
        if total is None:
            total = len(rows) + offset

        return self._enrich(rows), total

    def _enrich(self, rows: list[dict]) -> list[dict]:
        """Attach counterparty names and real consent state to a page of rows.

        Two batched queries for the whole page rather than two per row: a list
        view that issues N+1 queries becomes the slowest screen in the product
        exactly when a customer has enough transfers to care.

        has_active_consent matters more than it looks. TransferPublic defaults
        it to False, so an unenriched list reported "no consent" for transfers
        that had it - worse than showing nothing, because it reads as fact.
        """
        if not rows:
            return rows

        company_ids = {r["from_company_id"] for r in rows} | {
            r["to_company_id"] for r in rows
        }
        names: dict[str, str] = {}
        if company_ids:
            found = (
                self._db.table("companies")
                .select("id,legal_name")
                .in_("id", sorted(company_ids))
                .execute()
            ).data
            names = {c["id"]: c["legal_name"] for c in found}

        transfer_ids = [r["id"] for r in rows]
        grants = (
            self._db.table("consents")
            .select("id,transfer_id,scope_documents,expires_at,kind,supersedes_id")
            .in_("transfer_id", transfer_ids)
            .execute()
        ).data

        by_transfer: dict[str, dict] = {}
        withdrawn: set[str] = set()
        for row in grants:
            if row["kind"] == "withdrawal" and row.get("supersedes_id"):
                withdrawn.add(row["supersedes_id"])
            elif row["kind"] == "grant":
                by_transfer[row["transfer_id"]] = row

        now = datetime.now(timezone.utc)
        for row in rows:
            row["from_company_name"] = names.get(row["from_company_id"])
            row["to_company_name"] = names.get(row["to_company_id"])

            grant = by_transfer.get(row["id"])
            active = False
            scope: list[str] = []
            if grant and grant["id"] not in withdrawn:
                expires = grant.get("expires_at")
                lapsed = False
                if expires:
                    try:
                        moment = datetime.fromisoformat(expires)
                        if moment.tzinfo is None:
                            moment = moment.replace(tzinfo=timezone.utc)
                        lapsed = moment <= now
                    except (ValueError, TypeError):
                        # Fail closed: an unreadable expiry is not consent.
                        lapsed = True
                if not lapsed:
                    active = True
                    scope = list(grant.get("scope_documents") or [])

            row["has_active_consent"] = active
            row["consented_scope"] = scope

        return rows

    def get_transfer(self, *, transfer_id: UUID, company_id: UUID) -> dict:
        """Fetch one transfer, enriched with consent state and receipts."""
        transfer = self._get_transfer_as_party(transfer_id, company_id)

        grant = self._get_active_grant(transfer_id)
        documents = (
            self._db.table("transfer_documents")
            .select("*")
            .eq("transfer_id", str(transfer_id))
            .execute()
        ).data

        employee = self._get_employee(transfer["employee_ref_id"])

        from_company = self._get_company(UUID(transfer["from_company_id"]))
        to_company = self._get_company(UUID(transfer["to_company_id"]))

        return {
            **transfer,
            "from_company_name": from_company["legal_name"],
            "to_company_name": to_company["legal_name"],
            "employee": {
                "id": employee["id"],
                "full_name": employee["full_name"],
                "employee_code": employee.get("employee_code"),
                "employment_start": employee.get("employment_start"),
                "employment_end": employee.get("employment_end"),
            },
            "has_active_consent": grant is not None,
            "consented_scope": grant["scope_documents"] if grant else [],
            "documents": documents,
        }

    # =========================================================================
    # Lifecycle
    # =========================================================================

    def start_transfer(
        self,
        *,
        transfer_id: UUID,
        company_id: UUID,
        actor_id: UUID | None = None,
        request_id: str | None = None,
    ) -> dict:
        """Begin executing a transfer. Only the FORMER employer may do this.

        They hold the documents, so they are the only party who can release
        them. This returns the delivery grant, which is why the party check
        here is strict rather than "either party to the transfer".
        """
        transfer = self._get_transfer_as_party(transfer_id, company_id)

        if str(company_id) != transfer["from_company_id"]:
            logger.warning(
                "Company %s attempted to start transfer %s it does not send",
                company_id,
                transfer_id,
            )
            raise NotATransferPartyError(
                "Only the releasing company can start this transfer."
            )

        if transfer["status"] != "consented":
            raise TransferStateError(
                f"A transfer can only be started from 'consented' "
                f"(this one is '{transfer['status']}')."
            )

        # THE CONSENT GATE. The database would also refuse this transition, but
        # we must check first: by the time the database refuses we would already
        # have minted a delivery grant for documents nobody authorised.
        grant_record = self._get_active_grant(transfer_id)
        if grant_record is None:
            logger.warning(
                "Blocked start of transfer %s: no active consent", transfer_id
            )
            raise ConsentRequiredError(
                "This transfer has no active employee consent."
            )

        # Authorise ONLY what the employee actually consented to, which may be
        # narrower than what was requested.
        authorised = sorted(
            set(grant_record["scope_documents"]) & set(transfer["requested_documents"])
        )
        if not authorised:
            raise ConsentRequiredError(
                "The employee's consent does not cover any requested document."
            )

        # Two fulfilment routes, decided by whether the receiving company runs
        # anything that can accept a delivery.
        #
        # With an endpoint, this mints a delivery grant: a capability the
        # releasing company presents when pushing files there. Without one there
        # is nowhere for a grant to authorise delivery TO, so none is minted -
        # an unusable capability for real documents is worse than no capability,
        # because it looks like authority and cannot be exercised. The releasing
        # company hands the documents to the platform instead.
        delivery_endpoint = (transfer.get("metadata") or {}).get("delivery_endpoint")
        token: str | None = None
        grant = None

        if delivery_endpoint:
            self._validate_delivery_endpoint(delivery_endpoint)
            token, grant = issue_grant(
                transfer_id=transfer_id,
                from_company_id=UUID(transfer["from_company_id"]),
                to_company_id=UUID(transfer["to_company_id"]),
                document_types=authorised,
            )

        # Create the pending receipts before handing out the grant, so a
        # delivery report always has a row to land on.
        self._ensure_document_rows(transfer_id, authorised)

        # Move to in_progress. The database re-checks consent on this
        # transition, so a consent withdrawn moments ago still blocks it.
        self._update_status(transfer_id, "in_progress")

        to_company = self._get_company(UUID(transfer["to_company_id"]))
        from_company = self._get_company(UUID(transfer["from_company_id"]))

        if delivery_endpoint:
            self._instruct_release(
                transfer_id=transfer_id,
                company_id=company_id,
                transfer=transfer,
                from_company=from_company,
                to_company=to_company,
                authorised=authorised,
                delivery_endpoint=delivery_endpoint,
                token=token,
                grant=grant,
                actor_id=actor_id,
                request_id=request_id,
            )

        self._audit.record(
            actor_type="api_client",
            actor_id=actor_id,
            action="transfer.started",
            entity_type="transfer",
            entity_id=str(transfer_id),
            company_id=company_id,
            transfer_id=transfer_id,
            request_id=request_id,
            metadata={
                "authorised_documents": authorised,
                "fulfilment": "webhook" if delivery_endpoint else "upload",
                "grant_expires_at": grant.expires_at.isoformat() if grant else None,
            },
        )

        logger.info(
            "Transfer %s started (%s) with %s documents",
            transfer_id,
            "webhook" if delivery_endpoint else "upload",
            len(authorised),
        )
        return {
            "transfer_id": transfer_id,
            "status": "in_progress",
            "fulfilment": "webhook" if delivery_endpoint else "upload",
            "authorised_documents": authorised,
            "delivery_endpoint": delivery_endpoint,
            "delivery_grant": token,
            "grant_expires_at": grant.expires_at if grant else None,
        }

    def _instruct_release(
        self,
        *,
        transfer_id,
        company_id,
        transfer,
        from_company,
        to_company,
        authorised,
        delivery_endpoint,
        token,
        grant,
        actor_id,
        request_id,
    ) -> None:
        """Tell the releasing company's own system to push the files.

        Only reachable on the webhook route. Extracted so the upload route does
        not have to read past it to see what it does instead.
        """
        instruction = ReleaseInstruction(
            transfer_id=transfer_id,
            from_company_id=UUID(transfer["from_company_id"]),
            to_company_id=UUID(transfer["to_company_id"]),
            to_company_name=to_company["legal_name"],
            document_types=tuple(authorised),
            employee_ref_id=UUID(transfer["employee_ref_id"]),
            delivery_endpoint=delivery_endpoint,
            delivery_grant=token,
            expires_at=grant.expires_at.isoformat(),
        )

        webhook_url = from_company.get("hr_system_webhook_url")
        if webhook_url:
            try:
                self._connector.request_release(
                    webhook_url=webhook_url, instruction=instruction
                )
            except ConnectorError as exc:
                # Fail the transfer rather than leaving it stuck in_progress
                # with a live grant nobody will act on.
                self.fail_transfer(
                    transfer_id=transfer_id,
                    company_id=company_id,
                    actor_id=actor_id,
                    failure_code="connector_unreachable",
                    failure_detail="The releasing company's HR system could not be reached.",
                    request_id=request_id,
                )
                raise exc

    def record_receipts(
        self,
        *,
        transfer_id: UUID,
        company_id: UUID,
        receipts: list[DocumentReceiptInput],
        actor_id: UUID | None = None,
        request_id: str | None = None,
    ) -> list[dict]:
        """Record one party's report of what moved. Metadata only.

        Which side of the receipt is written depends on who is calling: the
        sending company files sender reports, the receiving company files
        receiver reports. Neither can write the other's half, which is what
        makes the checksum comparison meaningful.
        """
        transfer = self._get_transfer_as_party(transfer_id, company_id)

        if transfer["status"] not in ("in_progress", "completed"):
            raise TransferStateError(
                "Receipts can only be filed for a transfer that is in progress."
            )

        is_sender = str(company_id) == transfer["from_company_id"]

        grant_record = self._get_active_grant(transfer_id)
        authorised = set(grant_record["scope_documents"]) if grant_record else set()

        updated: list[dict] = []
        now = datetime.now(timezone.utc).isoformat()

        for receipt in receipts:
            # A receipt for a document outside the consented scope means
            # something was sent that should not have been. Refuse to record
            # it as legitimate - it needs a human, not a database row.
            if receipt.document_type not in authorised:
                logger.error(
                    "Receipt for unauthorised document type on transfer %s",
                    transfer_id,
                )
                raise DocumentScopeError()

            payload: dict[str, Any] = (
                {
                    "sender_checksum": receipt.checksum,
                    "sender_size_bytes": receipt.size_bytes,
                    "sent_at": now,
                }
                if is_sender
                else {
                    "receiver_checksum": receipt.checksum,
                    "receiver_size_bytes": receipt.size_bytes,
                    "received_at": now,
                }
            )

            result = (
                self._db.table("transfer_documents")
                .update(payload)
                .eq("transfer_id", str(transfer_id))
                .eq("document_type", receipt.document_type)
                .execute()
            )
            if not result.data:
                raise NotFoundError("No such document on this transfer.")
            updated.append(result.data[0])

        self._audit.record(
            actor_type="api_client",
            actor_id=actor_id,
            action="transfer.receipt_filed",
            entity_type="transfer",
            entity_id=str(transfer_id),
            company_id=company_id,
            transfer_id=transfer_id,
            request_id=request_id,
            metadata={
                "role": "sender" if is_sender else "receiver",
                "document_types": [r.document_type for r in receipts],
            },
        )

        mismatched = [d for d in updated if d.get("status") == "mismatched"]
        if mismatched:
            # Both sides reported and the checksums disagree. Loud, because it
            # means the document delivered is not the document sent.
            logger.error(
                "CHECKSUM MISMATCH on transfer %s for %s",
                transfer_id,
                [d["document_type"] for d in mismatched],
            )
            self._audit.record(
                actor_type="system",
                action="transfer.checksum_mismatch",
                entity_type="transfer",
                entity_id=str(transfer_id),
                company_id=company_id,
                transfer_id=transfer_id,
                outcome="failure",
                metadata={"document_types": [d["document_type"] for d in mismatched]},
            )

        return updated

    def complete_transfer(
        self,
        *,
        transfer_id: UUID,
        company_id: UUID,
        actor_id: UUID | None = None,
        request_id: str | None = None,
    ) -> dict:
        """Mark a transfer complete. Only the releasing company may do this."""
        transfer = self._get_transfer_as_party(transfer_id, company_id)

        if str(company_id) != transfer["from_company_id"]:
            raise NotATransferPartyError(
                "Only the releasing company can complete this transfer."
            )
        if transfer["status"] != "in_progress":
            raise TransferStateError(
                f"Only an in-progress transfer can be completed "
                f"(this one is '{transfer['status']}')."
            )

        self._update_status(
            transfer_id,
            "completed",
            extra={"completed_at": datetime.now(timezone.utc).isoformat()},
        )

        self._audit.record(
            actor_type="api_client",
            actor_id=actor_id,
            action="transfer.completed",
            entity_type="transfer",
            entity_id=str(transfer_id),
            company_id=company_id,
            transfer_id=transfer_id,
            request_id=request_id,
        )
        logger.info("Transfer %s completed", transfer_id)
        return self._get_transfer(transfer_id)

    def fail_transfer(
        self,
        *,
        transfer_id: UUID,
        company_id: UUID,
        failure_code: str,
        failure_detail: str | None = None,
        actor_id: UUID | None = None,
        request_id: str | None = None,
    ) -> dict:
        """Mark a transfer failed. Either party may report a failure."""
        transfer = self._get_transfer_as_party(transfer_id, company_id)

        if transfer["status"] in ("completed", "failed", "cancelled", "expired"):
            raise TransferStateError("This transfer has already finished.")

        self._update_status(
            transfer_id,
            "failed",
            extra={
                "failure_code": failure_code,
                # Bounded and caller-supplied, so it is truncated rather than
                # trusted to be a sensible length.
                "failure_detail": (failure_detail or "")[:1000] or None,
            },
        )

        self._audit.record(
            actor_type="api_client",
            actor_id=actor_id,
            action="transfer.failed",
            entity_type="transfer",
            entity_id=str(transfer_id),
            company_id=company_id,
            transfer_id=transfer_id,
            outcome="failure",
            request_id=request_id,
            metadata={"failure_code": failure_code},
        )
        return self._get_transfer(transfer_id)

    def cancel_transfer(
        self,
        *,
        transfer_id: UUID,
        company_id: UUID,
        actor_id: UUID | None = None,
        request_id: str | None = None,
    ) -> dict:
        """Cancel a transfer. Either party may cancel before execution begins."""
        transfer = self._get_transfer_as_party(transfer_id, company_id)

        if transfer["status"] not in ("requested", "consent_pending", "consented"):
            raise TransferStateError(
                f"A transfer that is '{transfer['status']}' cannot be cancelled."
            )

        self._update_status(transfer_id, "cancelled")

        self._audit.record(
            actor_type="api_client",
            actor_id=actor_id,
            action="transfer.cancelled",
            entity_type="transfer",
            entity_id=str(transfer_id),
            company_id=company_id,
            transfer_id=transfer_id,
            request_id=request_id,
        )
        return self._get_transfer(transfer_id)

    # =========================================================================
    # Internals
    # =========================================================================

    def _validate_delivery_endpoint(self, url: str) -> None:
        """Reject endpoints that would make us an SSRF proxy."""
        try:
            resolve_safe_url(url)
        except UnsafeUrlError as exc:
            logger.warning("Rejected unsafe delivery endpoint: %s", exc)
            raise InvalidDeliveryEndpointError() from exc

    def _ensure_document_rows(self, transfer_id: UUID, document_types: list[str]) -> None:
        existing = {
            row["document_type"]
            for row in (
                self._db.table("transfer_documents")
                .select("document_type")
                .eq("transfer_id", str(transfer_id))
                .execute()
            ).data
        }
        for doc_type in document_types:
            if doc_type in existing:
                continue
            (
                self._db.table("transfer_documents")
                .insert(
                    {
                        "transfer_id": str(transfer_id),
                        "document_type": doc_type,
                        "status": "pending",
                    }
                )
                .execute()
            )

    def _update_status(
        self, transfer_id: UUID, status: str, extra: dict | None = None
    ) -> None:
        payload = {"status": status}
        if extra:
            payload.update(extra)
        (
            self._db.table("transfers")
            .update(payload)
            .eq("id", str(transfer_id))
            .execute()
        )

    def _get_transfer_as_party(self, transfer_id: UUID, company_id: UUID) -> dict:
        """Fetch a transfer, or raise NotFound if the caller is not a party.

        NotFound, not Forbidden: a 403 would confirm the transfer exists, which
        leaks the existence of another company's business.
        """
        transfer = self._get_transfer(transfer_id)
        if str(company_id) not in (
            transfer["from_company_id"],
            transfer["to_company_id"],
        ):
            logger.warning(
                "Company %s attempted access to transfer %s it is not party to",
                company_id,
                transfer_id,
            )
            raise NotFoundError("Transfer not found.")
        return transfer

    def _get_transfer(self, transfer_id: UUID) -> dict:
        rows = (
            self._db.table("transfers")
            .select("*")
            .eq("id", str(transfer_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            raise NotFoundError("Transfer not found.")
        return rows[0]

    def _get_company(self, company_id: UUID) -> dict:
        rows = (
            self._db.table("companies")
            .select("id,legal_name,status,hr_system_webhook_url")
            .eq("id", str(company_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            raise CompanyNotEligibleError()
        return rows[0]

    def _get_employee(self, employee_ref_id: str) -> dict:
        rows = (
            self._db.table("employees_ref")
            .select("id,full_name,employee_code,employment_start,employment_end")
            .eq("id", str(employee_ref_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            raise NotFoundError("Employee record not found.")
        return rows[0]

    def _get_active_grant(self, transfer_id: UUID) -> dict | None:
        """The live consent grant for a transfer, if any.

        Mirrors ConsentService._get_active_grant. Duplicated deliberately: this
        module must not be able to proceed if the consent module is refactored
        in a way that changes its meaning, and the database enforces the same
        rule independently through has_active_consent().
        """
        rows = (
            self._db.table("consents")
            .select("id,scope_documents,expires_at,kind")
            .eq("transfer_id", str(transfer_id))
            .eq("kind", "grant")
            .limit(1)
            .execute()
        ).data
        if not rows:
            return None

        grant = rows[0]

        expires_at = grant.get("expires_at")
        if expires_at is not None:
            try:
                moment = datetime.fromisoformat(expires_at)
                if moment.tzinfo is None:
                    moment = moment.replace(tzinfo=timezone.utc)
                if moment <= datetime.now(timezone.utc):
                    return None
            except (ValueError, TypeError):
                # Fail closed: an unreadable expiry is treated as expired.
                logger.warning("Unparseable consent expiry on transfer %s", transfer_id)
                return None

        withdrawals = (
            self._db.table("consents")
            .select("id")
            .eq("supersedes_id", grant["id"])
            .limit(1)
            .execute()
        ).data
        if withdrawals:
            return None

        return grant
