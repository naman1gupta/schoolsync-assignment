"""Every 422 rule of a suggestion and an approval (openapi.yaml Suggestion, Column, Approval; A20, A29)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.config import ROOT
from app.domain.casting import DATE_FORMATS, ColumnType
from app.domain.design import (
    Approval,
    Column,
    ErrorKind,
    InvalidDesign,
    JsonPath,
    Meaning,
    Override,
    apply_overrides,
    column_json,
    columns_from_json,
    parse_approval,
    parse_suggestion,
    storable,
    validate_columns,
)

SUGGESTION_FILES = sorted((ROOT / "suggestions").glob("term_*/*.json"))


def column(
    source_name: object = "Roll_No", meaning: object = "student_id", type_: object = "text", **extra: object
) -> dict[str, object]:
    return {
        "source_name": source_name,
        "meaning": meaning,
        "type": type_,
        "can_be_empty": False,
        "part_of_id": True,
        **extra,
    }


def body(*columns: Any, **fields: Any) -> dict[str, Any]:
    return {"tenant_id": "green_valley", "dataset": "students", "columns": list(columns) or [column()], **fields}


def without(mapping: dict[str, Any], key: str) -> dict[str, Any]:
    return {name: value for name, value in mapping.items() if name != key}


def refusal(raw: object, tenant: str = "green_valley") -> list[tuple[ErrorKind, JsonPath]]:
    with pytest.raises(InvalidDesign) as caught:
        parse_suggestion(raw, tenant)
    return [(error.kind, error.path) for error in caught.value.errors]


# -- a valid suggestion -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", SUGGESTION_FILES, ids=lambda path: f"{path.parent.name}/{path.stem}")
def test_every_suggestion_file_parses(path: Path) -> None:
    raw = json.loads(path.read_text(encoding="utf-8"))

    suggestion = parse_suggestion(raw, raw["tenant_id"])

    assert suggestion.dataset == raw["dataset"]
    assert [c.source_name for c in suggestion.columns] == [c["source_name"] for c in raw["columns"]]
    assert all(c.confidence is not None for c in suggestion.columns)


def test_a_column_has_every_field_typed() -> None:
    raw = body(column("Date", "date", "date", format="DD/MM/YYYY", empty_values=["NA", "-"], confidence=0.8))

    (parsed,) = parse_suggestion(raw, "green_valley").columns

    assert parsed == Column(
        "Date", Meaning.DATE, ColumnType.DATE, False, True, "DD/MM/YYYY", ("NA", "-"), confidence=0.8
    )


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(without(body(), "tenant_id"), id="tenant_id left out"),
        pytest.param(body(tenant_id=None), id="tenant_id null"),
        pytest.param(body(column(format=None)), id="format null on a text column"),
        pytest.param(body(column(empty_values=None)), id="empty_values null"),
        pytest.param(body(column(confidence=None)), id="confidence null"),
        pytest.param(body(dataset="a"), id="one-letter dataset"),
        pytest.param(body(dataset="a" + "b" * 62), id="63-character dataset"),
        pytest.param(body(dataset="exam_marks_2"), id="dataset with digits and underscores"),
        pytest.param(body(column("x" * 200)), id="200-character source_name"),
        pytest.param(body(column("Present?")), id="source_name with punctuation"),
        pytest.param(body(column(" ")), id="source_name that is a space"),
        pytest.param(body(column(confidence=0)), id="confidence 0"),
        pytest.param(body(column(confidence=1)), id="confidence 1"),
        pytest.param(body(column(format="whatever")), id="a format on a text column"),
        pytest.param(body(column(empty_values=[])), id="no empty_values"),
        pytest.param(body(column(empty_values=[" AB ", ""])), id="empty_values that can never match"),
        pytest.param(body(column(note="hi"), extra={"x": 1}), id="extra fields"),
        *(pytest.param(body(column("D", "date", "date", format=f)), id=f) for f in DATE_FORMATS),
    ],
)
def test_accepted(raw: dict[str, Any]) -> None:
    assert parse_suggestion(raw, "green_valley").columns


# -- each 422 rule ----------------------------------------------------------------------------------------------

WRONG_TYPE, MISSING = ErrorKind.WRONG_TYPE, ErrorKind.MISSING
C0 = ("columns", 0)

Refusal = tuple[str, object, list[tuple[ErrorKind, JsonPath]]]

MISSING_FIELDS: list[Refusal] = [
    (f"{field} missing", body(without(column(), field)), [(MISSING, (*C0, field))])
    for field in ("source_name", "meaning", "type", "can_be_empty", "part_of_id")
]

REFUSED: list[Refusal] = [
    ("body is a list", [], [(WRONG_TYPE, ())]),
    ("body is null", None, [(WRONG_TYPE, ())]),
    ("dataset missing", without(body(), "dataset"), [(MISSING, ("dataset",))]),
    ("dataset is a number", body(dataset=5), [(WRONG_TYPE, ("dataset",))]),
    ("dataset is null", body(dataset=None), [(WRONG_TYPE, ("dataset",))]),
    ("dataset in capitals", body(dataset="Students"), [(ErrorKind.INVALID_DATASET, ("dataset",))]),
    ("dataset starts with a digit", body(dataset="1st"), [(ErrorKind.INVALID_DATASET, ("dataset",))]),
    ("dataset of 64 characters", body(dataset="a" * 64), [(ErrorKind.INVALID_DATASET, ("dataset",))]),
    ("dataset with a newline", body(dataset="students\n"), [(ErrorKind.INVALID_DATASET, ("dataset",))]),
    ("dataset with a hyphen", body(dataset="exam-marks"), [(ErrorKind.INVALID_DATASET, ("dataset",))]),
    ("dataset empty", body(dataset=""), [(ErrorKind.INVALID_DATASET, ("dataset",))]),
    ("tenant_id of another tenant", body(tenant_id="sunrise"), [(ErrorKind.TENANT_MISMATCH, ("tenant_id",))]),
    ("tenant_id is a number", body(tenant_id=7), [(WRONG_TYPE, ("tenant_id",))]),
    ("columns missing", without(body(), "columns"), [(MISSING, ("columns",))]),
    ("columns is an object", body(columns={"a": 1}), [(WRONG_TYPE, ("columns",))]),
    ("columns is empty", body(columns=[]), [(ErrorKind.NO_COLUMNS, ("columns",))]),
    ("a column is a string", body(columns=["Roll_No"]), [(WRONG_TYPE, C0)]),
    *MISSING_FIELDS,
    ("source_name empty", body(column("")), [(ErrorKind.INVALID_SOURCE_NAME, (*C0, "source_name"))]),
    ("source_name of 201", body(column("x" * 201)), [(ErrorKind.INVALID_SOURCE_NAME, (*C0, "source_name"))]),
    ("source_name a number", body(column(5)), [(WRONG_TYPE, (*C0, "source_name"))]),
    ("source_name with NUL", body(column("Roll\x00No")), [(ErrorKind.UNSTORABLE_TEXT, (*C0, "source_name"))]),
    ("source_name surrogate", body(column("Roll\ud800")), [(ErrorKind.UNSTORABLE_TEXT, (*C0, "source_name"))]),
    ("unknown meaning", body(column(meaning="roll_number")), [(ErrorKind.UNKNOWN_MEANING, (*C0, "meaning"))]),
    ("meaning in capitals", body(column(meaning="Student_ID")), [(ErrorKind.UNKNOWN_MEANING, (*C0, "meaning"))]),
    ("meaning a number", body(column(meaning=3)), [(WRONG_TYPE, (*C0, "meaning"))]),
    ("unknown type", body(column(type_="string")), [(ErrorKind.UNKNOWN_TYPE, (*C0, "type"))]),
    ("type int", body(column(type_="int")), [(ErrorKind.UNKNOWN_TYPE, (*C0, "type"))]),
    ("can_be_empty a string", body(column(can_be_empty="false")), [(WRONG_TYPE, (*C0, "can_be_empty"))]),
    ("part_of_id 1", body(column(part_of_id=1)), [(WRONG_TYPE, (*C0, "part_of_id"))]),
    ("can_be_empty null", body(column(can_be_empty=None)), [(WRONG_TYPE, (*C0, "can_be_empty"))]),
    ("part_of_id null", body(column(part_of_id=None)), [(WRONG_TYPE, (*C0, "part_of_id"))]),
    ("source_name null", body(column(None)), [(WRONG_TYPE, (*C0, "source_name"))]),
    ("meaning null", body(column(meaning=None)), [(WRONG_TYPE, (*C0, "meaning"))]),
    ("type null", body(column(type_=None)), [(WRONG_TYPE, (*C0, "type"))]),
    ("columns null", body(columns=None), [(WRONG_TYPE, ("columns",))]),
    ("date with no format", body(column("D", "date", "date")), [(ErrorKind.DATE_WITHOUT_FORMAT, (*C0, "format"))]),
    (
        "date format in lower case",
        body(column("D", "date", "date", format="dd/mm/yyyy")),
        [(ErrorKind.DATE_WITHOUT_FORMAT, (*C0, "format"))],
    ),
    (
        "date format unknown",
        body(column("D", "date", "date", format="YYYY/MM/DD")),
        [(ErrorKind.DATE_WITHOUT_FORMAT, (*C0, "format"))],
    ),
    ("date format a number", body(column("D", "date", "date", format=5)), [(WRONG_TYPE, (*C0, "format"))]),
    (
        "format null on a date",
        body(column("D", "date", "date", format=None)),
        [(ErrorKind.DATE_WITHOUT_FORMAT, (*C0, "format"))],
    ),
    ("empty_values a string", body(column(empty_values="AB")), [(WRONG_TYPE, (*C0, "empty_values"))]),
    ("empty_values with a number", body(column(empty_values=["AB", 0])), [(WRONG_TYPE, (*C0, "empty_values"))]),
    (
        "empty_values with NUL",
        body(column(empty_values=["A\x00"])),
        [(ErrorKind.UNSTORABLE_TEXT, (*C0, "empty_values"))],
    ),
    ("confidence above 1", body(column(confidence=1.5)), [(ErrorKind.INVALID_CONFIDENCE, (*C0, "confidence"))]),
    ("confidence below 0", body(column(confidence=-0.1)), [(ErrorKind.INVALID_CONFIDENCE, (*C0, "confidence"))]),
    ("confidence NaN", body(column(confidence=float("nan"))), [(ErrorKind.INVALID_CONFIDENCE, (*C0, "confidence"))]),
    ("confidence true", body(column(confidence=True)), [(WRONG_TYPE, (*C0, "confidence"))]),
    ("confidence a string", body(column(confidence="0.9")), [(WRONG_TYPE, (*C0, "confidence"))]),
    (
        "two columns share a source_name",
        body(column(), column(meaning="student_name")),
        [(ErrorKind.DUPLICATE_SOURCE_NAME, ("columns", 1, "source_name"))],
    ),
    (
        "two columns share a meaning",
        body(column(), column("Admission No")),
        [(ErrorKind.DUPLICATE_MEANING, ("columns", 1, "meaning"))],
    ),
    (
        "two columns both mean other",
        body(column("A", "other"), column("B", "other")),
        [(ErrorKind.DUPLICATE_MEANING, ("columns", 1, "meaning"))],
    ),
]


@pytest.mark.parametrize(("raw", "expected"), [pytest.param(r, e, id=i) for i, r, e in REFUSED])
def test_refused(raw: object, expected: list[tuple[ErrorKind, JsonPath]]) -> None:
    assert refusal(raw) == expected


def test_every_error_is_reported_at_once_in_body_order() -> None:
    raw = body(
        column("Date", "date", "date"),
        column("Name", "student_name", "string"),
        column("Date", "student_name"),
        dataset="Students",
        tenant_id="sunrise",
    )

    assert refusal(raw) == [
        (ErrorKind.TENANT_MISMATCH, ("tenant_id",)),
        (ErrorKind.INVALID_DATASET, ("dataset",)),
        (ErrorKind.UNKNOWN_TYPE, ("columns", 1, "type")),
        (ErrorKind.DATE_WITHOUT_FORMAT, ("columns", 0, "format")),
        (ErrorKind.DUPLICATE_SOURCE_NAME, ("columns", 2, "source_name")),
    ]


def test_an_error_names_its_column() -> None:
    with pytest.raises(InvalidDesign) as caught:
        parse_suggestion(body(column("Att_Date", "date", "date")), "sunrise")

    (error,) = [e for e in caught.value.errors if e.kind is ErrorKind.DATE_WITHOUT_FORMAT]
    assert error.column == "Att_Date"
    assert error.message.startswith('column "Att_Date": a date column needs a format, one of: DD/MM/YYYY')


def test_a_duplicate_names_both_columns() -> None:
    with pytest.raises(InvalidDesign) as caught:
        parse_suggestion(body(column("Roll_No"), column("Admission No")), "green_valley")

    assert [e.message for e in caught.value.errors] == [
        'column "Admission No": the meaning student_id is already used by column "Roll_No".'
    ]


def test_a_source_name_that_breaks_a_rule_is_never_echoed() -> None:
    with pytest.raises(InvalidDesign) as caught:
        parse_suggestion(body(column("x" * 201, meaning="nope")), "green_valley")

    assert {e.column for e in caught.value.errors} == {None}
    assert all(e.message.startswith("columns[0]: ") for e in caught.value.errors)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Admission No", True),
        ("élève \U0001f600", True),
        (json.loads('"\\ud83d\\ude00"'), True),  # an escaped surrogate pair is one character
        ("a\x00b", False),
        ("\ud800", False),
        (json.loads('"\\udc00"'), False),  # JSON lets a lone surrogate through
    ],
)
def test_storable_text_has_no_nul_and_no_lone_surrogate(text: str, expected: bool) -> None:
    assert storable(text) is expected


def test_validate_columns_needs_at_least_one_column() -> None:
    assert [e.kind for e in validate_columns([])] == [ErrorKind.NO_COLUMNS]


# -- approvals --------------------------------------------------------------------------------------------------

STUDENTS = parse_suggestion(
    json.loads((ROOT / "suggestions/term_1/green_valley_students.json").read_text()), "green_valley"
)


def test_an_approval_with_nothing_in_it_is_valid() -> None:
    assert parse_approval({}) == Approval(None, ())
    assert parse_approval({"approved_by": None, "columns": None}) == Approval(None, ())


def test_null_in_an_optional_field_means_left_out() -> None:
    """A29: null is the same as leaving the field out, in a suggestion and in an approval's overrides."""
    with_nulls = body(column(format=None, empty_values=None, confidence=None), tenant_id=None)
    left_out = without(body(column()), "tenant_id")
    every_field_null = dict.fromkeys(("meaning", "type", "format", "can_be_empty", "part_of_id", "empty_values"))

    assert parse_suggestion(with_nulls, "green_valley") == parse_suggestion(left_out, "green_valley")
    assert parse_suggestion(with_nulls, "green_valley").columns[0].empty_values == ()
    approval = parse_approval({"columns": [{"source_name": "Roll_No", **every_field_null}]})
    assert approval.overrides == (Override("Roll_No"),)
    assert apply_overrides(STUDENTS.columns, approval.overrides) == STUDENTS.columns


def test_an_approval_parses_its_overrides() -> None:
    raw = {
        "approved_by": "tests",
        "note": "ignored",
        "columns": [
            {"source_name": "Roll_No", "type": "text", "confidence": 1},
            {"source_name": "Section", "part_of_id": True},
        ],
    }

    assert parse_approval(raw) == Approval(
        "tests", (Override("Roll_No", type=ColumnType.TEXT), Override("Section", part_of_id=True))
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param([], [(WRONG_TYPE, ())], id="body is a list"),
        pytest.param({"approved_by": 5}, [(WRONG_TYPE, ("approved_by",))], id="approved_by a number"),
        pytest.param({"columns": {}}, [(WRONG_TYPE, ("columns",))], id="columns an object"),
        pytest.param(
            {"columns": [{"source_name": None, "type": "text"}]},
            [(WRONG_TYPE, (*C0, "source_name"))],
            id="source_name null",
        ),
        pytest.param({"columns": ["Roll_No"]}, [(WRONG_TYPE, C0)], id="an override is a string"),
        pytest.param({"columns": [{"type": "text"}]}, [(MISSING, (*C0, "source_name"))], id="no source_name"),
        pytest.param(
            {"columns": [{"source_name": 1}]}, [(WRONG_TYPE, (*C0, "source_name"))], id="source_name a number"
        ),
        pytest.param(
            {"columns": [{"source_name": "Roll_No", "meaning": "roll"}]},
            [(ErrorKind.UNKNOWN_MEANING, (*C0, "meaning"))],
            id="unknown meaning",
        ),
        pytest.param(
            {"columns": [{"source_name": "Roll_No", "part_of_id": "yes"}]},
            [(WRONG_TYPE, (*C0, "part_of_id"))],
            id="part_of_id a string",
        ),
    ],
)
def test_an_approval_refused(raw: object, expected: list[tuple[ErrorKind, JsonPath]]) -> None:
    with pytest.raises(InvalidDesign) as caught:
        parse_approval(raw)

    assert [(e.kind, e.path) for e in caught.value.errors] == expected


def test_overrides_change_only_the_fields_given() -> None:
    merged = apply_overrides(
        STUDENTS.columns, [Override("Roll_No", type=ColumnType.TEXT), Override("Section", part_of_id=True)]
    )

    before = {c.source_name: c for c in STUDENTS.columns}
    after = {c.source_name: c for c in merged}
    assert [c.source_name for c in merged] == [c.source_name for c in STUDENTS.columns]
    assert after["Roll_No"] == Column(
        "Roll_No", Meaning.STUDENT_ID, ColumnType.TEXT, False, True, confidence=before["Roll_No"].confidence
    )
    assert after["Section"].part_of_id
    assert {n: c for n, c in after.items() if n not in ("Roll_No", "Section")} == {
        n: c for n, c in before.items() if n not in ("Roll_No", "Section")
    }


def test_false_and_empty_overrides_are_applied() -> None:
    columns = (Column("Marks", Meaning.MARKS, ColumnType.INTEGER, True, True, empty_values=("AB",)),)

    (merged,) = apply_overrides(columns, [Override("Marks", can_be_empty=False, part_of_id=False, empty_values=())])

    assert (merged.can_be_empty, merged.part_of_id, merged.empty_values) == (False, False, ())


def test_no_overrides_leave_the_suggestion_as_it_is() -> None:
    assert apply_overrides(STUDENTS.columns, []) == STUDENTS.columns


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        pytest.param(
            [Override("Roll No", type=ColumnType.TEXT)],
            [(ErrorKind.UNKNOWN_SOURCE_NAME, ("columns", 0, "source_name"))],
            id="unknown source_name",
        ),
        pytest.param(
            [Override("Roll_No", type=ColumnType.TEXT), Override("Roll_No", part_of_id=True)],
            [(ErrorKind.DUPLICATE_OVERRIDE, ("columns", 1, "source_name"))],
            id="a column overridden twice",
        ),
        pytest.param(
            [Override("Class", type=ColumnType.DATE)],
            [(ErrorKind.DATE_WITHOUT_FORMAT, ("columns", 2, "format"))],
            id="made a date without a format",
        ),
        pytest.param(
            [Override("Name", meaning=Meaning.STUDENT_ID)],
            [(ErrorKind.DUPLICATE_MEANING, ("columns", 1, "meaning"))],
            id="made a meaning repeat",
        ),
    ],
)
def test_overrides_refused(overrides: list[Override], expected: list[tuple[ErrorKind, JsonPath]]) -> None:
    with pytest.raises(InvalidDesign) as caught:
        apply_overrides(STUDENTS.columns, overrides)

    assert [(e.kind, e.path) for e in caught.value.errors] == expected


def test_a_format_given_with_the_type_makes_a_valid_date() -> None:
    merged = apply_overrides(STUDENTS.columns, [Override("Class", type=ColumnType.DATE, format="YYYY-MM-DD")])

    assert merged[2].type is ColumnType.DATE
    assert merged[2].format == "YYYY-MM-DD"


# -- stored columns ---------------------------------------------------------------------------------------------


def test_column_json_is_the_contracts_column() -> None:
    """format only when there is one (the contract's format is never null); empty_values always; confidence when
    known. design_only, as a saved version shows a column: no confidence, and a format only on a date (A9)."""
    date = Column("Date", Meaning.DATE, ColumnType.DATE, False, True, "DD/MM/YYYY", ("NA",), 0.9)
    text = Column("Name", Meaning.STUDENT_NAME, ColumnType.TEXT, True, False)
    text_with_format = Column("Name", Meaning.STUDENT_NAME, ColumnType.TEXT, True, False, "DD/MM/YYYY")

    assert column_json(date) == {
        "source_name": "Date",
        "meaning": "date",
        "type": "date",
        "can_be_empty": False,
        "part_of_id": True,
        "format": "DD/MM/YYYY",
        "empty_values": ["NA"],
        "confidence": 0.9,
    }
    assert column_json(date, design_only=True) == {k: v for k, v in column_json(date).items() if k != "confidence"}
    assert column_json(text_with_format)["format"] == "DD/MM/YYYY"  # a suggestion keeps it for a later approval
    assert column_json(text_with_format, design_only=True) == column_json(text)
    assert column_json(text) == {
        "source_name": "Name",
        "meaning": "student_name",
        "type": "text",
        "can_be_empty": True,
        "part_of_id": False,
        "empty_values": [],
    }


def test_stored_columns_read_back_as_they_were() -> None:
    stored = json.loads(json.dumps([column_json(column) for column in STUDENTS.columns]))

    assert columns_from_json(stored) == STUDENTS.columns


@pytest.mark.parametrize(
    "stored",
    [
        {"source_name": "Name"},
        [],
        [{"source_name": "Name", "meaning": "student_name"}],
        [column_json(Column("A", Meaning.OTHER, ColumnType.TEXT, True, False))] * 2,
    ],
    ids=["not a list", "no columns", "a column missing fields", "a repeated column"],
)
def test_corrupt_stored_columns_fail_loudly(stored: object) -> None:
    with pytest.raises(ValueError, match="stored columns are not a valid design"):
        columns_from_json(stored)
