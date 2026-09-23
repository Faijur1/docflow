"""Reading a bulk manifest.

This is the part of bulk processing most likely to be handed something
unexpected, because the file comes out of a spreadsheet: byte-order marks,
Windows line endings, quoted commas, addresses containing newlines, a blank
last line, and columns the exporter added on its own.

Two properties matter more than the parsing:

  * Validation is the SAME validation. Every row is assembled into a
    TransferCreateRequest, so a manifest cannot accept anything the
    single-transfer endpoint would refuse.
  * Errors do not carry values. transfer_batch_rows is built not to hold
    personal data, and a message quoting the cell that failed would put it
    back.
"""

from __future__ import annotations

import uuid

import pytest

from app.core.config import settings
from app.services.batch_manifest import (
    ManifestError,
    parse_manifest,
)

CALLER = uuid.UUID("11111111-1111-1111-1111-111111111111")
FROM = uuid.UUID("22222222-2222-2222-2222-222222222222")

HEADER = "employee_full_name,employee_email,from_company_id,requested_documents"


def manifest(*lines: str, header: str = HEADER) -> bytes:
    return ("\n".join([header, *lines]) + "\n").encode("utf-8")


def row(
    name: str = "Asha Menon",
    email: str = "asha@example.com",
    company: uuid.UUID | str = FROM,
    documents: str = "salary_slip",
) -> str:
    return f"{name},{email},{company},{documents}"


def parse(*lines: str, header: str = HEADER, caller: uuid.UUID = CALLER):
    return parse_manifest(manifest(*lines, header=header), receiving_company_id=caller)


# -----------------------------------------------------------------------------
# The ordinary case
# -----------------------------------------------------------------------------


def test_reads_rows_into_requests() -> None:
    parsed = parse(row(), row(email="ravi@example.com", documents="form_16"))

    assert len(parsed.rows) == 2
    assert not parsed.errors
    assert parsed.rows[0].payload.employee.full_name == "Asha Menon"
    assert parsed.rows[1].payload.requested_documents == ["form_16"]


def test_row_numbers_are_the_lines_the_operator_sees() -> None:
    """Header included, so "row 3" means line 3 of their file.

    Numbering data rows from one instead would be off by one against every
    spreadsheet, on the only handle anybody has back to a person.
    """
    parsed = parse(row(), row(email="ravi@example.com"))

    assert [r.row_number for r in parsed.rows] == [2, 3]


def test_several_documents_are_pipe_separated() -> None:
    parsed = parse(row(documents="salary_slip|form_16|experience_letter"))

    # Sorted and de-duplicated by the model, exactly as a single transfer is.
    assert parsed.rows[0].payload.requested_documents == [
        "experience_letter",
        "form_16",
        "salary_slip",
    ]


def test_optional_columns_are_carried_through() -> None:
    parsed = parse_manifest(
        (
            f"{HEADER},employee_code,employment_start,employment_end\n"
            f"{row()},E-99,2023-01-01,2026-01-01\n"
        ).encode(),
        receiving_company_id=CALLER,
    )

    payload = parsed.rows[0].payload
    assert payload.employee.employee_code == "E-99"
    assert payload.employee.employment_start.isoformat() == "2023-01-01"


def test_the_hash_identifies_the_file() -> None:
    """Idempotency rests on this: the same bytes must give the same hash."""
    once = parse(row())
    twice = parse(row())
    different = parse(row(email="other@example.com"))

    assert once.content_hash == twice.content_hash
    assert once.content_hash != different.content_hash


# -----------------------------------------------------------------------------
# What spreadsheets actually produce
# -----------------------------------------------------------------------------


def test_a_byte_order_mark_is_stripped() -> None:
    """Excel writes one, and it lands on the first header name.

    Without handling, the file is rejected for missing a column it plainly
    has - and the operator is told to add a column that is already there.
    """
    raw = b"\xef\xbb\xbf" + manifest(row())

    parsed = parse_manifest(raw, receiving_company_id=CALLER)

    assert len(parsed.rows) == 1


def test_windows_line_endings() -> None:
    raw = (HEADER + "\r\n" + row() + "\r\n").encode()

    parsed = parse_manifest(raw, receiving_company_id=CALLER)

    assert len(parsed.rows) == 1
    assert parsed.rows[0].payload.employee.full_name == "Asha Menon"


def test_a_quoted_comma_is_part_of_the_name() -> None:
    parsed = parse('"Menon, Asha",asha@example.com,' + f"{FROM},salary_slip")

    assert parsed.rows[0].payload.employee.full_name == "Menon, Asha"


def test_a_newline_inside_a_quoted_field_does_not_shift_row_numbers() -> None:
    """Physical lines are counted, so a multi-line cell does not desynchronise.

    If row numbers came from a counter instead, every row after a multi-line
    field would point the operator at the wrong line of their file.
    """
    raw = (
        HEADER
        + "\n"
        + '"Asha\nMenon",asha@example.com,'
        + f"{FROM},salary_slip\n"
        + row(email="ravi@example.com")
        + "\n"
    ).encode()

    parsed = parse_manifest(raw, receiving_company_id=CALLER)

    assert len(parsed.rows) == 2
    # The second data row starts on line 4, because the first spans two lines.
    assert parsed.rows[1].row_number == 4


def test_a_trailing_blank_line_is_not_a_row() -> None:
    raw = (HEADER + "\n" + row() + "\n\n").encode()

    parsed = parse_manifest(raw, receiving_company_id=CALLER)

    assert len(parsed.rows) == 1
    assert not parsed.errors


def test_unknown_columns_are_ignored_rather_than_refused() -> None:
    """HR exports carry their own columns; rejecting them would be a poor trade.

    The values are never read, so they are never stored.
    """
    parsed = parse_manifest(
        (
            f"{HEADER},cost_centre,manager\n"
            f"{row()},CC-1,Someone Else\n"
        ).encode(),
        receiving_company_id=CALLER,
    )

    assert len(parsed.rows) == 1


def test_whitespace_around_values_is_trimmed() -> None:
    parsed = parse(f"  Asha Menon  ,  asha@example.com  ,  {FROM}  ,  salary_slip  ")

    assert parsed.rows[0].payload.employee.full_name == "Asha Menon"


# -----------------------------------------------------------------------------
# Files that are rejected whole
# -----------------------------------------------------------------------------


def test_an_empty_file_is_refused() -> None:
    with pytest.raises(ManifestError):
        parse_manifest(b"", receiving_company_id=CALLER)


def test_a_header_with_no_data_is_refused() -> None:
    with pytest.raises(ManifestError, match="no data"):
        parse_manifest((HEADER + "\n").encode(), receiving_company_id=CALLER)


def test_missing_required_columns_names_them() -> None:
    with pytest.raises(ManifestError, match="from_company_id"):
        parse(
            "Asha Menon,asha@example.com,salary_slip",
            header="employee_full_name,employee_email,requested_documents",
        )


def test_duplicate_columns_are_refused() -> None:
    """csv keeps the last silently, which is a coin toss over whose address
    receives a consent request."""
    with pytest.raises(ManifestError, match="duplicate columns"):
        parse(
            f"Asha,asha@example.com,ravi@example.com,{FROM},salary_slip",
            header=(
                "employee_full_name,employee_email,employee_email,"
                "from_company_id,requested_documents"
            ),
        )


def test_a_file_that_is_not_utf8_is_refused() -> None:
    raw = (HEADER + "\n").encode() + b"Asha \xff\xfe,a@b.co,x,salary_slip\n"

    with pytest.raises(ManifestError, match="UTF-8"):
        parse_manifest(raw, receiving_company_id=CALLER)


def test_a_binary_spreadsheet_is_refused() -> None:
    """A .xlsx renamed to .csv, which is the most likely wrong file."""
    raw = (HEADER + "\n").encode() + b"PK\x03\x04\x00\x00fake xlsx body\n"

    with pytest.raises(ManifestError, match="does not look like a CSV"):
        parse_manifest(raw, receiving_company_id=CALLER)


def test_too_many_rows_is_refused_whole() -> None:
    lines = [row(email=f"person{n}@example.com") for n in range(settings.BULK_MAX_ROWS + 1)]

    with pytest.raises(ManifestError, match="more than"):
        parse(*lines)


def test_a_file_over_the_byte_cap_is_refused() -> None:
    raw = b"x" * (settings.BULK_MAX_BYTES + 1)

    with pytest.raises(ManifestError, match="larger than"):
        parse_manifest(raw, receiving_company_id=CALLER)


# -----------------------------------------------------------------------------
# Rows that fail without taking the file down
# -----------------------------------------------------------------------------


def test_one_bad_row_does_not_reject_the_others() -> None:
    """Re-uploading to fix one typo would send every other employee a second
    consent request."""
    parsed = parse(
        row(),
        row(email="not-an-address"),
        row(email="ravi@example.com"),
    )

    assert len(parsed.rows) == 2
    assert len(parsed.errors) == 1
    assert parsed.errors[0].row_number == 3


@pytest.mark.parametrize(
    "line,expected",
    [
        (row(email="not-an-address"), "email"),
        (row(name=""), "full_name"),
        (row(company="not-a-uuid"), "from_company_id"),
        (row(documents=""), "requested_documents"),
        (row(documents="passport"), "requested_documents"),
    ],
)
def test_invalid_rows_name_the_field(line: str, expected: str) -> None:
    parsed = parse(line)

    assert not parsed.rows
    assert parsed.errors[0].code == "invalid_row"
    assert expected in parsed.errors[0].detail


def test_repeated_document_types_collapse_rather_than_accumulate() -> None:
    """The model de-duplicates, so "salary_slip|salary_slip" is one document.

    Worth pinning because it is why the per-transfer document cap cannot be
    reached from a manifest at all: there are six document types against a cap
    of ten, and repeats collapse. A row cannot use this to request more than
    the single-transfer flow would allow - not because the manifest checks,
    but because the same model does.
    """
    parsed = parse(row(documents="salary_slip|salary_slip|salary_slip"))

    assert parsed.rows[0].payload.requested_documents == ["salary_slip"]


def test_every_document_type_together_is_still_within_the_cap() -> None:
    types = [
        "salary_slip",
        "form_16",
        "experience_letter",
        "relieving_letter",
        "offer_letter",
        "pf_uan_details",
    ]
    parsed = parse(row(documents="|".join(types)))

    assert len(parsed.rows[0].payload.requested_documents) == len(types)
    assert len(types) <= settings.MAX_DOCUMENTS_PER_TRANSFER


def test_employment_dates_are_ordered_by_the_same_rule() -> None:
    parsed = parse_manifest(
        (
            f"{HEADER},employment_start,employment_end\n"
            f"{row()},2026-01-01,2023-01-01\n"
        ).encode(),
        receiving_company_id=CALLER,
    )

    assert parsed.errors[0].code == "invalid_row"
    assert "employment_end" in parsed.errors[0].detail


# -----------------------------------------------------------------------------
# Checks the single-transfer flow gets for free
# -----------------------------------------------------------------------------


def test_the_same_person_twice_is_an_error() -> None:
    """Two transfers for one person means two consent emails - the harm the
    per-transfer budget exists to prevent, arriving another way."""
    parsed = parse(row(), row())

    assert len(parsed.rows) == 1
    assert parsed.errors[0].code == "duplicate_row"
    assert "row 2" in parsed.errors[0].detail


def test_the_same_person_at_a_different_employer_is_fine() -> None:
    """Someone can legitimately have worked at two of the named companies."""
    other = uuid.uuid4()
    parsed = parse(row(), row(company=other))

    assert len(parsed.rows) == 2
    assert not parsed.errors


def test_duplicate_detection_ignores_address_case() -> None:
    parsed = parse(row(email="asha@example.com"), row(email="ASHA@example.com"))

    assert parsed.errors[0].code == "duplicate_row"


def test_requesting_from_yourself_is_refused_per_row() -> None:
    parsed = parse(row(company=CALLER))

    assert parsed.errors[0].code == "self_transfer"


# -----------------------------------------------------------------------------
# Errors must not carry the data
# -----------------------------------------------------------------------------


SENSITIVE = "asha.menon.private@example.com"
# The local part on its own, because an invalid address is often a mangled
# version of a real one and the leak is the recognisable half.
SENSITIVE_LOCAL = "asha.menon.private"


def test_an_error_never_quotes_the_value_that_failed() -> None:
    """The reason an error report can be read, and pasted, without leaking.

    pydantic carries the offending input on every error, so including it is the
    natural thing to write. It is also how an employee's address ends up in a
    table built not to hold one.

    The addresses below must be genuinely invalid AND recognisable. An earlier
    version of this test used "...@example.com-bad", which pydantic accepts as
    a valid address - so the row never failed, no error was produced, and the
    test passed against code that did leak. Verified by reinstating the leak
    and watching this fail.
    """
    parsed = parse(
        f"Asha Menon,{SENSITIVE_LOCAL}@@example.com,{FROM},salary_slip",
        f"Ravi Kumar,{SENSITIVE_LOCAL},{FROM},salary_slip",
    )

    assert len(parsed.errors) == 2, "both rows must actually have failed"

    for error in parsed.errors:
        assert SENSITIVE_LOCAL not in error.detail
        # Not "no @ anywhere": the generic reason legitimately says "an email
        # address must have an @-sign". What must not appear is the value.
        assert "Asha" not in error.detail
        assert "Ravi" not in error.detail


def test_the_reason_still_says_which_field_was_wrong() -> None:
    """Withholding the value must not reduce the message to nothing useful."""
    parsed = parse(f"Asha Menon,{SENSITIVE_LOCAL},{FROM},salary_slip")

    assert "email" in parsed.errors[0].detail


def test_a_duplicate_error_points_at_a_row_not_a_person() -> None:
    parsed = parse(row(email=SENSITIVE), row(email=SENSITIVE))

    assert SENSITIVE not in parsed.errors[0].detail
    assert "row 2" in parsed.errors[0].detail


def test_error_detail_fits_the_column() -> None:
    """transfer_batch_rows.error_detail is capped at 500 characters, and an
    over-long message would fail the insert rather than the row."""
    parsed = parse(row(name="", email="bad", company="bad", documents="nope"))

    assert len(parsed.errors[0].detail) <= 500
