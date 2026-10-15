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

import hashlib
import logging
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from supabase import Client

from app.core.config import settings
from app.core.delivery_grant import issue_grant
from app.core.document_crypto import (
    DocumentCryptoError,
    decrypt_document,
    encrypt_document,
)
from app.core.document_storage import DocumentStorageError, build_path
from app.core.document_storage import fetch as fetch_blob
from app.core.document_storage import remove as remove_blob
from app.core.document_storage import store as store_blob
from app.core.file_types import detect_document_type
from app.core.exceptions import ConsentRequiredError, DocFlowError, NotFoundError
from app.core.hashing import email_blind_index, phone_blind_index
from app.core.url_safety import UnsafeUrlError, resolve_safe_url
from app.schemas.transfer import (
    DocumentReceiptInput,
    EmployeeReferenceInput,
    TransferCreateRequest,
)
from app.services.audit_service import AuditService
from app.services.consent_notice import permits_platform_custody
from app.services.document_custody import REASON_COLLECTED, purge_document
from app.services.connectors import ConnectorError, HRSystemConnector, ReleaseInstruction

logger = logging.getLogger(__name__)


class AssignedFilterNeedsAPersonError(DocFlowError):
    """"Mine" was asked for by something that is not a person.

    An API key has nobody behind it, so there is no "mine" to return. Refused
    rather than answered with an empty list, because an empty list would read
    as "you hold nothing" when the truth is that the question does not apply.
    """

    status_code = 409
    message = (
        "Filtering by who is handling a request only applies to a signed-in "
        "person, not to an API key."
    )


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


class DocumentCustodyNotPermittedError(DocFlowError):
    """The employee's consent predates the platform holding document bytes.

    Notice v1.0.0 told them "We do not store the contents of your documents",
    and that text is snapshotted into their consent record. Uploading against
    such a transfer would contradict what they actually agreed to, so the route
    is closed to it permanently rather than until someone changes a setting.
    """

    status_code = 409
    message = (
        "This transfer's consent does not permit documents to pass through "
        "DocFlow. The releasing company must deliver them directly."
    )


class UnsupportedDocumentFormatError(DocFlowError):
    status_code = 400
    message = "Only PDF, PNG or JPEG documents can be sent."


class DocumentTooLargeError(DocFlowError):
    status_code = 413
    message = "That document is larger than this platform accepts."


class DocumentCustodyUnavailableError(DocFlowError):
    """The platform cannot take documents right now, and it is not the caller.

    Raised when encryption or object storage fails: a missing or malformed
    master key, an unreachable bucket, a write that did not land. All of those
    are ours, and all of them previously arrived as "An internal error
    occurred." - which tells a company nothing and invites them to retry with a
    different file, or to conclude their document is the problem.

    503 rather than 500 because the distinction is the useful part: the request
    was valid and the fault is on this side. The specific cause is logged and
    deliberately not returned - "DOCUMENT_ENCRYPTION_KEY is not set" is an
    operator's sentence, not something to hand a customer.
    """

    status_code = 503
    message = (
        "Documents cannot be accepted at the moment. This is a problem on our "
        "side, not with your file. Please try again shortly."
    )


class DocumentNotHeldError(DocFlowError):
    """There is nothing to collect.

    Either the releasing company has not sent this document yet, or it has
    already been collected and the bytes released. Both are the same answer to
    the caller - "not here" - and distinguishing them would tell a receiving
    company whether a document it cannot have once existed.
    """

    status_code = 404
    message = "That document is not available to collect."


class DocumentAlreadySentError(DocFlowError):
    """A document report, once given, is final - including this one."""

    status_code = 409
    message = "That document has already been sent for this transfer."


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
        location_id: UUID | None = None,
        assigned: str | None = None,
        acting_user_id: UUID | None = None,
    ) -> tuple[list[dict], int]:
        """List transfers this company is a party to, in either direction.

        The company filter is part of the query, not a post-filter in Python. A
        forgotten post-filter returns other tenants' rows; a filter in the query
        cannot be forgotten silently.

        location_id, when given, restricts the RELEASING direction to employees
        tagged to that branch. It does not touch the receiving direction: the
        employee's branch is a fact about the former employer's structure, so
        it says nothing about which of the receiving company's branches should
        handle their own request. Callers divide that work with the claim
        queue instead.

        assigned narrows by who holds the transfer - "mine" or "unclaimed".
        Filtered in the query, like everything else here: filtering a page
        after fetching it would narrow what the reader sees while leaving
        `total` describing the unfiltered set, so the pager would offer pages
        that do not exist.

        PostgREST cannot express NOT EXISTS, so the ids this company holds
        live claims on are read first and used as an IN or NOT IN set. That
        set is one row per claimed transfer, which is bounded by how much work
        a company has in flight rather than by its history.

        Both empty cases are safe to send as they are: in.() matches nothing
        and not.in.() excludes nothing, which is what each one should mean.
        That was verified against the database, not assumed.
        """
        # Paginate in the QUERY, not in Python. Fetching every row and slicing
        # afterwards meant `total` was silently capped by PostgREST's maximum
        # response size, and memory grew with the size of the tenant.
        query = self._db.table("transfers").select("*", count="exact")

        allowed: list[str] = []
        # The ids the claim filter decided on, kept for the guard below.
        claim_scope: list[str] = []
        if location_id is None:
            query = query.or_(
                f"from_company_id.eq.{company_id},to_company_id.eq.{company_id}"
            )
        else:
            # Everything received, plus only the releases for this branch. Both
            # halves stay in the query for the reason given above.
            allowed = self._employee_refs_at_location(company_id, location_id)
            if allowed:
                ids = ",".join(allowed)
                query = query.or_(
                    f"to_company_id.eq.{company_id},"
                    f"and(from_company_id.eq.{company_id},"
                    f"employee_ref_id.in.({ids}))"
                )
            else:
                # No employees tagged to this branch yet, so there is nothing
                # to release. Narrowing to the receiving side is the honest
                # result; an empty IN list is not valid syntax to send.
                query = query.eq("to_company_id", str(company_id))

        if assigned == "mine":
            if acting_user_id is None:
                # An API key has nobody behind it, so "mine" names no one. The
                # same reason it cannot claim.
                raise AssignedFilterNeedsAPersonError()
            mine = self._claimed_transfer_ids(company_id, only_user=acting_user_id)
            claim_scope = mine
            # An empty list is fine to send: PostgREST reads in.() as matching
            # nothing, which is the honest answer when this person holds
            # nothing. Checked against the real database rather than assumed -
            # an earlier version of this used a sentinel uuid to work around a
            # syntax error that does not exist.
            query = query.in_("id", mine)
        elif assigned == "unclaimed":
            claimed = self._claimed_transfer_ids(company_id)
            claim_scope = claimed
            if claimed:
                # The generic filter form rather than .not_.in_, because the
                # operator is then written where a reader can see it.
                query = query.filter("id", "not.in", f"({','.join(claimed)})")
            # With nothing claimed, every transfer is unclaimed. not.in.() is
            # accepted and excludes nothing, so this guard only skips a
            # predicate that would do no work.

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
            # The same defence for the branch rule. A query builder that
            # mishandled the nested and() would widen this silently, and the
            # rows it leaked would look entirely ordinary.
            # The same defence for the claim rule. A widened filter here
            # would show one person another's work, or show claimed requests
            # in a queue meant to hold only free ones.
            if assigned == "mine" and row["id"] not in claim_scope:
                logger.error(
                    "Assignment filter failure in list_transfers: %s not held "
                    "by user %s",
                    row["id"],
                    acting_user_id,
                )
                raise NotFoundError()
            if assigned == "unclaimed" and row["id"] in claim_scope:
                logger.error(
                    "Assignment filter failure in list_transfers: %s is "
                    "claimed but appeared in the unclaimed queue",
                    row["id"],
                )
                raise NotFoundError()
            if (
                location_id is not None
                and row["from_company_id"] == str(company_id)
                and row["employee_ref_id"] not in allowed
            ):
                logger.error(
                    "Location filter failure in list_transfers for company %s "
                    "at branch %s",
                    company_id,
                    location_id,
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

    def get_transfer(
        self,
        *,
        transfer_id: UUID,
        company_id: UUID,
        location_id: UUID | None = None,
    ) -> dict:
        """Fetch one transfer, enriched with consent state and receipts."""
        transfer = self._get_transfer_as_party(transfer_id, company_id)
        self._assert_location_scope(transfer, company_id, location_id)

        grant = self._get_active_grant(transfer_id)
        # An explicit projection, not select("*"). This row carries the wrapped
        # data key and the storage path, and a transfer response is readable by
        # BOTH parties. The response schema would drop them, but that is a
        # silent protection that holds only while nobody adds a field; not
        # reading them is a protection that holds regardless.
        documents = [
            self._public_document(row)
            for row in (
                self._db.table("transfer_documents")
                .select(
                    "document_type,status,sender_checksum,receiver_checksum,"
                    "sender_size_bytes,sent_at,received_at,failure_code,"
                    "media_type,collected_at,storage_path,bytes_deleted_at"
                )
                .eq("transfer_id", str(transfer_id))
                .execute()
            ).data
        ]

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
            # Derived, and deliberately not the endpoint URL. The interface
            # needs to know which way this transfer is fulfilled - offering an
            # upload on a webhook transfer would be a control that always
            # fails - but a receiving company's endpoint is not the other
            # party's business.
            "fulfilment": (
                "webhook"
                if (transfer.get("metadata") or {}).get("delivery_endpoint")
                else "upload"
            ),
            "documents": documents,
        }

    @staticmethod
    def _public_document(row: dict) -> dict:
        """Shape one document row for a response, deriving custody state.

        `in_custody` is derived rather than stored. The underlying truth is a
        storage path that has not yet been purged, and exposing either column
        raw would tell both parties where the object lives; the question the
        interface actually has is "is there a file here to collect", which is a
        boolean.

        `collected_at` is deliberately visible to both parties. The releasing
        company learning when their document was picked up is the point of a
        handover record, not a leak.
        """
        return {
            "document_type": row["document_type"],
            "status": row["status"],
            "sender_checksum": row.get("sender_checksum"),
            "receiver_checksum": row.get("receiver_checksum"),
            "sender_size_bytes": row.get("sender_size_bytes"),
            "sent_at": row.get("sent_at"),
            "received_at": row.get("received_at"),
            "failure_code": row.get("failure_code"),
            "media_type": row.get("media_type"),
            "collected_at": row.get("collected_at"),
            "in_custody": bool(row.get("storage_path"))
            and not row.get("bytes_deleted_at"),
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

    def store_uploaded_document(
        self,
        *,
        transfer_id: UUID,
        company_id: UUID,
        document_type: str,
        blob: bytes,
        actor_id: UUID | None = None,
        request_id: str | None = None,
    ) -> dict:
        """Take one document into custody for an already-consented transfer.

        Every check runs before a single byte is encrypted or stored. Refusing
        after the object is written would leave a document held for a transfer
        that was not entitled to it, and the retention story then depends on a
        cleanup path rather than on never having accepted it.

        The order is deliberate: who is asking, then whether the employee's
        consent permits this at all, then whether this particular document is
        covered, then what the bytes actually are.
        """
        transfer = self._get_transfer_as_party(transfer_id, company_id)

        if str(company_id) != transfer["from_company_id"]:
            logger.warning(
                "Company %s attempted to upload for transfer %s it does not send",
                company_id,
                transfer_id,
            )
            raise NotATransferPartyError(
                "Only the releasing company can send documents for this transfer."
            )

        if transfer["status"] != "in_progress":
            raise TransferStateError(
                f"Documents can only be sent for a transfer that is in progress "
                f"(this one is '{transfer['status']}')."
            )

        # The upload route exists for a receiving company with nowhere to
        # deliver to. If it has an endpoint, the documents go there directly and
        # the platform stays out of the data path - which is the arrangement
        # both companies' own consents were given against wherever possible.
        if (transfer.get("metadata") or {}).get("delivery_endpoint"):
            raise TransferStateError(
                "This transfer is delivered to the receiving company's own "
                "endpoint, so documents are not sent through DocFlow."
            )

        # THE CUSTODY GATE. What the employee was told, not what the platform
        # can do. See consent_notice.permits_platform_custody.
        grant = self._get_active_grant(transfer_id)
        if grant is None:
            raise ConsentRequiredError(
                "This transfer has no active employee consent."
            )
        if not permits_platform_custody(grant.get("consent_text_version")):
            logger.warning(
                "Blocked upload for transfer %s: consent version %s does not "
                "permit platform custody",
                transfer_id,
                grant.get("consent_text_version"),
            )
            raise DocumentCustodyNotPermittedError()

        # Covered by the consent, not merely by the request. An employee who
        # approved two of three documents must not have the third carried by an
        # interface that forgot which is which.
        if document_type not in set(grant.get("scope_documents") or []):
            logger.error(
                "Upload of unauthorised document type for transfer %s", transfer_id
            )
            raise DocumentScopeError()

        row = self._get_document_row(transfer_id, document_type)
        if row["status"] != "pending":
            raise DocumentAlreadySentError()
        if row.get("storage_path"):
            raise DocumentAlreadySentError()

        size = len(blob)
        if size == 0:
            raise UnsupportedDocumentFormatError("That file is empty.")
        if size > settings.UPLOAD_MAX_BYTES:
            raise DocumentTooLargeError(
                f"That document is {size} bytes; the limit is "
                f"{settings.UPLOAD_MAX_BYTES}."
            )

        # What the bytes are, not what they were called. See core.file_types.
        # Kept rather than discarded: collection needs it to serve a correct
        # Content-Type, and re-detecting later would mean decrypting a document
        # to answer a question already answered here.
        media_type = detect_document_type(blob)
        if media_type is None:
            raise UnsupportedDocumentFormatError()

        # The platform computes this rather than accepting a number from the
        # sender: it is the only party that has seen the bytes it is storing.
        checksum = hashlib.sha256(blob).hexdigest()

        try:
            sealed = encrypt_document(
                blob, transfer_id=str(transfer_id), document_type=document_type
            )
        except DocumentCryptoError as exc:
            # Names the setting in the log, says nothing specific to the caller.
            logger.error("Cannot encrypt for transfer %s: %s", transfer_id, exc)
            raise DocumentCustodyUnavailableError() from exc

        path = build_path(transfer_id, document_type)
        try:
            store_blob(path, sealed.ciphertext)
        except DocumentStorageError as exc:
            logger.error("Cannot store document for transfer %s: %s", transfer_id, exc)
            # The write may have landed partially. Nothing references this path,
            # so remove it rather than leave an encrypted object no row knows
            # about and no retention sweep will ever look for.
            remove_blob(path)
            raise DocumentCustodyUnavailableError() from exc

        now = datetime.now(timezone.utc).isoformat()
        try:
            (
                self._db.table("transfer_documents")
                .update(
                    {
                        "storage_path": path,
                        "storage_key_wrapped": sealed.wrapped_key,
                        "storage_nonce": sealed.nonce,
                        "storage_bytes": size,
                        "media_type": media_type,
                        "sender_checksum": checksum,
                        "sender_size_bytes": size,
                        "sent_at": now,
                        "uploaded_at": now,
                        "uploaded_by": str(actor_id) if actor_id else None,
                    }
                )
                .eq("id", row["id"])
                .execute()
            )
        except Exception:
            # The row did not take the blob, so nothing may reference it. Remove
            # it rather than leave an encrypted document nobody will ever read
            # and no retention sweep will ever find.
            remove_blob(path)
            raise

        updated = self._get_document_row(transfer_id, document_type)

        self._audit.record(
            actor_type="api_client",
            actor_id=actor_id,
            action="transfer.document_uploaded",
            entity_type="transfer_document",
            entity_id=str(row["id"]),
            company_id=company_id,
            transfer_id=transfer_id,
            request_id=request_id,
            # Metadata only. Never the filename, never the checksum's file, and
            # never the storage path - the last would put an object key into a
            # record that is deliberately readable by both companies.
            metadata={
                "document_type": document_type,
                "size_bytes": size,
                "custody": "platform",
            },
        )

        logger.info(
            "Document %s taken into custody for transfer %s (%s bytes)",
            document_type,
            transfer_id,
            size,
        )

        return {
            "transfer_id": transfer_id,
            "document_type": document_type,
            # The 0009 trigger decides this from the checksums; report what the
            # database settled on rather than what was intended.
            "status": updated["status"],
            "sender_checksum": checksum,
            "size_bytes": size,
            "uploaded_at": updated["uploaded_at"],
            "awaiting_upload": self._awaiting_upload(transfer_id),
        }

    def _get_document_row(self, transfer_id: UUID, document_type: str) -> dict:
        rows = (
            self._db.table("transfer_documents")
            .select("*")
            .eq("transfer_id", str(transfer_id))
            .eq("document_type", document_type)
            .limit(1)
            .execute()
        ).data
        if not rows:
            # The rows are created from the consented scope when the transfer
            # starts, so a missing one means this document was never authorised.
            raise DocumentScopeError()
        return rows[0]

    def _awaiting_upload(self, transfer_id: UUID) -> list[str]:
        """Consented documents this transfer is still waiting on."""
        rows = (
            self._db.table("transfer_documents")
            .select("document_type,storage_path,bytes_deleted_at")
            .eq("transfer_id", str(transfer_id))
            .execute()
        ).data
        return sorted(
            r["document_type"]
            for r in rows
            if not r.get("storage_path") and not r.get("bytes_deleted_at")
        )

    def collect_document(
        self,
        *,
        transfer_id: UUID,
        company_id: UUID,
        document_type: str,
        actor_id: UUID | None = None,
        request_id: str | None = None,
    ) -> tuple[bytes, str, dict]:
        """Hand one held document to the receiving company.

        Returns (plaintext, media_type, row). The caller is responsible for
        releasing the bytes AFTER the response has actually been delivered -
        see the router. Doing it here would delete the document before anyone
        had received it, which is the one ordering that cannot be recovered
        from without a re-upload.

        The mirror image of the upload guards: the RECEIVING company, not the
        releasing one.
        """
        transfer = self._get_transfer_as_party(transfer_id, company_id)

        if str(company_id) != transfer["to_company_id"]:
            logger.warning(
                "Company %s attempted to collect from transfer %s it does not receive",
                company_id,
                transfer_id,
            )
            raise NotATransferPartyError(
                "Only the receiving company can collect documents for this transfer."
            )

        if transfer["status"] != "in_progress":
            raise TransferStateError(
                f"Documents can only be collected while a transfer is in "
                f"progress (this one is '{transfer['status']}')."
            )

        # A company with an endpoint is delivered to there. Collection exists
        # for the one that has nowhere to receive.
        if (transfer.get("metadata") or {}).get("delivery_endpoint"):
            raise TransferStateError(
                "This transfer delivers to your own endpoint, so documents are "
                "not collected through DocFlow."
            )

        # Consent still gates reading, not only writing. A withdrawal between
        # upload and collection must stop the document being handed over, and
        # the bytes are released by that withdrawal anyway - this refuses before
        # discovering that.
        grant = self._get_active_grant(transfer_id)
        if grant is None:
            raise ConsentRequiredError(
                "This transfer has no active employee consent."
            )
        if document_type not in set(grant.get("scope_documents") or []):
            logger.error(
                "Collection of unauthorised document type for transfer %s", transfer_id
            )
            raise DocumentScopeError()

        row = self._get_document_row(transfer_id, document_type)
        if not row.get("storage_path") or row.get("bytes_deleted_at"):
            raise DocumentNotHeldError()

        try:
            ciphertext = fetch_blob(row["storage_path"])
        except DocumentStorageError as exc:
            logger.error(
                "Cannot fetch document for transfer %s: %s", transfer_id, exc
            )
            raise DocumentCustodyUnavailableError() from exc

        try:
            plaintext = decrypt_document(
                ciphertext,
                wrapped_key=row["storage_key_wrapped"],
                nonce=row["storage_nonce"],
                transfer_id=str(transfer_id),
                document_type=document_type,
            )
        except DocumentCryptoError as exc:
            # Includes the case where the ciphertext no longer authenticates
            # against this row. That is not a caller error and must not be
            # reported as a missing document: something is wrong with our
            # storage, and a human should see it.
            logger.error(
                "Cannot decrypt document for transfer %s: %s", transfer_id, exc
            )
            raise DocumentCustodyUnavailableError() from exc

        self._audit.record(
            actor_type="api_client",
            actor_id=actor_id,
            action="transfer.document_collected",
            entity_type="transfer_document",
            entity_id=str(row["id"]),
            company_id=company_id,
            transfer_id=transfer_id,
            request_id=request_id,
            metadata={
                "document_type": document_type,
                "size_bytes": row.get("storage_bytes"),
            },
        )

        logger.info(
            "Document %s collected for transfer %s", document_type, transfer_id
        )
        return plaintext, row.get("media_type") or "application/octet-stream", row

    def release_collected_document(
        self,
        *,
        transfer_id: UUID,
        company_id: UUID,
        row: dict,
        actor_id: UUID | None = None,
        request_id: str | None = None,
    ) -> None:
        """Delete the bytes once the receiving company has them.

        Called after the response is delivered, never before. Notice v2.0.0
        promises deletion "as soon as {to_company} has received them", and this
        is the sentence being kept.

        Never raises. A document that was successfully handed over must not be
        reported as a failed download because the cleanup stumbled; the
        retention sweep will find anything left behind, and it applies the same
        cap either way.
        """
        try:
            purge_document(
                self._db,
                self._audit,
                row=row,
                transfer_id=transfer_id,
                reason=REASON_COLLECTED,
                company_id=company_id,
                actor_type="api_client",
                actor_id=actor_id,
                request_id=request_id,
                mark_collected=True,
            )
        except Exception:
            logger.exception(
                "Document %s was collected but its bytes could not be released "
                "for transfer %s; the retention sweep will remove them",
                row.get("document_type"),
                transfer_id,
            )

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

    def _claimed_transfer_ids(
        self, company_id: UUID, *, only_user: UUID | None = None
    ) -> list[str]:
        """Transfers this company holds a LIVE claim on.

        Scoped by company_id: another company's claims say nothing about which
        of this company's transfers are free, and a claim is never disclosed
        across the boundary anyway.

        Released rows are excluded - they are history, and a transfer whose
        claim was handed back is unclaimed again.
        """
        query = (
            self._db.table("transfer_assignments")
            .select("transfer_id")
            .eq("company_id", str(company_id))
            .is_("released_at", "null")
        )
        if only_user is not None:
            query = query.eq("claimed_by", str(only_user))
        return [str(r["transfer_id"]) for r in query.execute().data]

    def _employee_refs_at_location(
        self, company_id: UUID, location_id: UUID
    ) -> list[str]:
        """This company's former employees tagged to one branch.

        The source_company_id predicate is defence in depth, not the control.
        A guessed branch id belonging to another company would return their
        employees' ids, but the transfer query then requires
        from_company_id = this company - and an employees_ref row's
        source_company_id IS the releasing company, so those ids can never
        match a transfer this company released. Removing this predicate does
        not open a leak, which is why no test fails when it goes; it stays
        because it costs nothing and the reasoning above is a property of the
        current data model rather than a guarantee.
        """
        rows = (
            self._db.table("employees_ref")
            .select("id")
            .eq("source_company_id", str(company_id))
            .eq("location_id", str(location_id))
            .execute()
        ).data
        return [str(r["id"]) for r in rows]

    def _assert_location_scope(
        self, transfer: dict, company_id: UUID, location_id: UUID | None
    ) -> None:
        """The branch rule, applied to a transfer fetched by its id.

        This is the part most likely to be missed, and the failure is a member
        of one branch reading another branch's transfer by direct id - which no
        test of the list view would notice. C-1 was exactly this: a gate that
        existed and was applied to no endpoint.

        Only the releasing direction is restricted; see list_transfers.
        """
        if location_id is None:
            return
        if transfer["from_company_id"] != str(company_id):
            return

        allowed = self._employee_refs_at_location(company_id, location_id)
        if transfer["employee_ref_id"] not in allowed:
            logger.warning(
                "User at branch %s attempted access to transfer %s released "
                "for another branch",
                location_id,
                transfer["id"],
            )
            # NotFound, matching the tenant rule: a 403 would confirm that a
            # transfer exists for an employee of a branch they cannot see.
            raise NotFoundError("Transfer not found.")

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
            # consent_text_version is part of the grant's meaning, not decoration:
            # it decides whether this transfer's documents may pass through the
            # platform at all. Omitting it made the custody gate read None and
            # refuse every upload, which would have looked like a consent fault.
            .select("id,scope_documents,expires_at,kind,consent_text_version")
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
