"""Parse and validate a bulk transfer manifest.

WHAT THIS MODULE IS FOR
-----------------------
Turning an uploaded CSV into either a list of requests the existing
single-transfer flow can execute, or a list of reasons why it cannot. Nothing
here talks to the database and nothing here creates anything, which is why it
can be tested exhaustively against the file shapes that actually turn up:
spreadsheet exports with a byte-order mark, Windows line endings, quoted
commas, addresses containing newlines, and a trailing blank line.

VALIDATION IS NOT REIMPLEMENTED HERE
------------------------------------
Every row is assembled into a `TransferCreateRequest` and validated by the same
pydantic model the single-transfer endpoint uses. Email shape, document types,
the per-transfer document cap, employment date ordering and the https rule on a
delivery endpoint all come from one definition.

A second, looser validator for the bulk path is the obvious shortcut and the
wrong one: the two would drift, and the bulk path - the one that runs fifty at
a time without a human reading each result - would be the one that drifted
quietly.

WHAT NEVER LEAVES THIS MODULE
-----------------------------
The values. An error carries a row number, a machine-readable code and a
reason; never the cell that failed. `transfer_batch_rows` is built not to hold
personal data, and a validation message quoting an employee's address would put
it straight back. The operator holds the file and resolves a row number against
it - which they can do and we cannot.
"""

from __future__ import annotations

import csv
import hashlib
import io
from dataclasses import dataclass
from uuid import UUID

from pydantic import ValidationError

from app.core.config import settings
from app.core.exceptions import DocFlowError
from app.schemas.transfer import TransferCreateRequest

# Columns every manifest must carry.
REQUIRED_COLUMNS = frozenset(
    {
        "employee_full_name",
        "employee_email",
        "from_company_id",
        "requested_documents",
    }
)

# Recognised but not required. Anything else is ignored rather than refused:
# these files come out of HR systems that add columns of their own, and
# rejecting a manifest for carrying an extra field would be a poor trade. The
# extra values are never read, so they are never stored.
OPTIONAL_COLUMNS = frozenset(
    {"employee_code", "employment_start", "employment_end"}
)

# Separator inside requested_documents. Not a comma, because the file is
# comma-delimited and quoting a list inside a CSV cell is exactly the kind of
# detail a spreadsheet export gets wrong.
DOCUMENT_SEPARATOR = "|"


class ManifestError(DocFlowError):
    """The file cannot be read as a manifest at all.

    Structural, so it rejects the whole upload and writes nothing. A file with
    no header row or forty thousand lines is a mistake to fix and send again,
    not a batch with some bad rows in it.
    """

    status_code = 400
    message = "That file could not be read as a manifest."


@dataclass(frozen=True, slots=True)
class ManifestRow:
    """One line that produced a valid request."""

    row_number: int
    payload: TransferCreateRequest


@dataclass(frozen=True, slots=True)
class ManifestRowError:
    """One line that did not, and why - without saying what was in it."""

    row_number: int
    code: str
    detail: str


@dataclass(frozen=True, slots=True)
class ParsedManifest:
    rows: tuple[ManifestRow, ...]
    errors: tuple[ManifestRowError, ...]
    content_hash: str

    @property
    def total(self) -> int:
        return len(self.rows) + len(self.errors)


def parse_manifest(
    raw: bytes, *, receiving_company_id: UUID
) -> ParsedManifest:
    """Read a manifest and validate every row.

    Raises ManifestError when the FILE is unusable. Returns per-row errors when
    individual lines are: one bad address should not reject forty-nine good
    ones, and an operator who has to re-upload the whole file to fix one typo
    will send fifty more consent emails doing it.
    """
    if not raw:
        raise ManifestError("That file is empty.")

    if len(raw) > settings.BULK_MAX_BYTES:
        raise ManifestError(
            f"That file is larger than {settings.BULK_MAX_BYTES} bytes."
        )

    content_hash = hashlib.sha256(raw).hexdigest()

    try:
        # utf-8-sig strips a byte-order mark if present. Excel writes one, and
        # without this the first header becomes "﻿employee_full_name" and
        # the file is rejected for a missing column it plainly has.
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ManifestError(
            "That file is not valid UTF-8. Export it as UTF-8 CSV and try again."
        ) from exc

    if "\x00" in text:
        # A NUL byte means this is not really a text file - most often a
        # spreadsheet saved in its native format rather than exported.
        raise ManifestError(
            "That file does not look like a CSV. Export it as CSV and try again."
        )

    reader = csv.DictReader(io.StringIO(text, newline=""))

    fieldnames = reader.fieldnames
    if not fieldnames:
        raise ManifestError("That file has no header row.")

    headers = [(name or "").strip().lower() for name in fieldnames]
    _reject_duplicate_headers(headers)

    missing = REQUIRED_COLUMNS - set(headers)
    if missing:
        raise ManifestError(
            "That manifest is missing required columns: "
            + ", ".join(sorted(missing))
            + "."
        )

    rows: list[ManifestRow] = []
    errors: list[ManifestRowError] = []
    seen: dict[tuple[str, str], int] = {}

    for record in reader:
        # line_num counts physical lines, so it survives a quoted field
        # containing newlines. It is also the number the operator sees when
        # they open the file, header included - "row 7" means line 7.
        line = reader.line_num

        values = _normalise(record, headers)
        if not any(values.values()):
            # A trailing blank line, which every text editor adds and which is
            # not an error in anyone's mind but a parser's.
            continue

        if len(rows) + len(errors) >= settings.BULK_MAX_ROWS:
            raise ManifestError(
                f"That manifest has more than {settings.BULK_MAX_ROWS} rows. "
                "Split it into smaller files."
            )

        error = _duplicate_or_self(values, seen, line, receiving_company_id)
        if error is not None:
            errors.append(error)
            continue

        try:
            payload = _build_request(values)
        except ValidationError as exc:
            errors.append(
                ManifestRowError(
                    row_number=line,
                    code="invalid_row",
                    detail=_describe(exc),
                )
            )
            continue
        except ValueError as exc:
            errors.append(
                ManifestRowError(
                    row_number=line, code="invalid_row", detail=str(exc)[:500]
                )
            )
            continue

        rows.append(ManifestRow(row_number=line, payload=payload))

    if not rows and not errors:
        raise ManifestError("That manifest has a header row but no data.")

    return ParsedManifest(
        rows=tuple(rows), errors=tuple(errors), content_hash=content_hash
    )


# -----------------------------------------------------------------------------
# Internals
# -----------------------------------------------------------------------------


def _reject_duplicate_headers(headers: list[str]) -> None:
    """Two columns with one name is ambiguous, and csv resolves it silently.

    DictReader keeps the last occurrence, so a file with two `employee_email`
    columns would be read using whichever the exporter happened to write
    second. That is a coin toss over whose address gets a consent request.
    """
    seen: set[str] = set()
    duplicates: set[str] = set()
    for name in headers:
        if name in seen:
            duplicates.add(name)
        seen.add(name)

    if duplicates:
        raise ManifestError(
            "That manifest has duplicate columns: "
            + ", ".join(sorted(duplicates))
            + ". Each column may appear once."
        )


def _normalise(record: dict, headers: list[str]) -> dict[str, str]:
    """Lower-cased keys, stripped values, and no None.

    csv gives None for a short row and a list for a long one; both become
    empty strings here so the pydantic model gets a consistent shape and
    produces its usual message rather than a TypeError.
    """
    values: dict[str, str] = {}
    for original, key in zip(record.keys(), headers):
        raw = record.get(original)
        if isinstance(raw, list):
            # A row with more fields than headers. Keep the first; the row is
            # malformed and the model will usually reject it anyway.
            raw = raw[0] if raw else ""
        values[key] = (raw or "").strip()
    return values


def _duplicate_or_self(
    values: dict[str, str],
    seen: dict[tuple[str, str], int],
    line: int,
    receiving_company_id: UUID,
) -> ManifestRowError | None:
    """Two checks the single-transfer flow gets for free.

    A DUPLICATE is the same person against the same former employer twice in
    one file. It would create two transfers for one person and send them two
    consent requests - which is the harm the per-transfer consent budget exists
    to prevent, arriving through a different door. Almost always a mistake in
    the export, so it is an error rather than a warning.

    A SELF-TRANSFER is caught here rather than at creation only to save a round
    trip; create_transfer refuses it regardless.
    """
    email = values.get("employee_email", "").lower()
    company = values.get("from_company_id", "").lower()

    if company and company == str(receiving_company_id).lower():
        return ManifestRowError(
            row_number=line,
            code="self_transfer",
            detail="A company cannot request documents from itself.",
        )

    if email and company:
        key = (email, company)
        first = seen.get(key)
        if first is not None:
            return ManifestRowError(
                row_number=line,
                code="duplicate_row",
                detail=(
                    f"The same employee and former employer already appear on "
                    f"row {first}. Remove one of them."
                ),
            )
        seen[key] = line

    return None


def _build_request(values: dict[str, str]) -> TransferCreateRequest:
    """Assemble the same request object the single-transfer endpoint receives."""
    documents = [
        part.strip()
        for part in values.get("requested_documents", "").split(DOCUMENT_SEPARATOR)
        if part.strip()
    ]

    employee: dict[str, object] = {
        "full_name": values.get("employee_full_name", ""),
        "email": values.get("employee_email", ""),
    }
    # Omitted rather than sent empty: the model's optional fields default to
    # None, and an empty string is not a missing value to pydantic.
    for column, field in (
        ("employee_code", "employee_code"),
        ("employment_start", "employment_start"),
        ("employment_end", "employment_end"),
    ):
        if values.get(column):
            employee[field] = values[column]

    return TransferCreateRequest(
        from_company_id=values.get("from_company_id", ""),
        employee=employee,
        requested_documents=documents,
    )


def _describe(exc: ValidationError) -> str:
    """Field names and reasons. Never the submitted value.

    pydantic carries the offending input on every error, and including it would
    be the natural thing to do - it is also how an employee's email address
    ends up in a table built not to hold one, and in an error report that gets
    pasted into a ticket.
    """
    parts = []
    for error in exc.errors():
        location = ".".join(str(piece) for piece in error["loc"]) or "row"
        reason = str(error["msg"]).removeprefix("Value error, ")
        parts.append(f"{location}: {reason}")

    return "; ".join(parts)[:500]
