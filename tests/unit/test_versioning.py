"""Design hashes and change types (brief rule 8; openapi.yaml ChangeType; A8, A9, A11)."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain.casting import DATE_FORMATS, ColumnType
from app.domain.design import Column, Meaning, parse_suggestion
from app.domain.versioning import Change, ChangeType, canonical_json, canonicalize, design_hash, diff

INT, DEC, TEXT, DATE = ColumnType.INTEGER, ColumnType.DECIMAL, ColumnType.TEXT, ColumnType.DATE

ROLL = Column("Roll_No", Meaning.STUDENT_ID, TEXT, can_be_empty=False, part_of_id=True)
NAME = Column("Name", Meaning.STUDENT_NAME, TEXT, can_be_empty=False, part_of_id=False)
MARKS = Column("Marks", Meaning.MARKS, INT, can_be_empty=True, part_of_id=False, empty_values=("AB",))
DOB = Column("DOB", Meaning.DATE_OF_BIRTH, DATE, can_be_empty=False, part_of_id=False, format="DD-MM-YYYY")
HOUSE = Column("House", Meaning.HOUSE, TEXT, can_be_empty=True, part_of_id=False)
V1 = (ROLL, NAME, MARKS, DOB)


# -- the design hash --------------------------------------------------------------------------------------------


def test_hash_ignores_confidence_column_order_and_defaults() -> None:
    """A9: confidence is the model's guess; column order, repeats in empty_values and a left-out default say nothing."""
    roll = {
        "source_name": "Roll_No",
        "meaning": "student_id",
        "type": "text",
        "can_be_empty": False,
        "part_of_id": True,
    }
    left_out = parse_suggestion({"dataset": "students", "columns": [roll]}, "green_valley").columns
    given = parse_suggestion(
        {"dataset": "students", "columns": [{**roll, "empty_values": [], "confidence": 0.7}]}, "green_valley"
    ).columns
    shuffled = (
        replace(DOB, confidence=0.4),
        replace(MARKS, empty_values=("AB", "AB"), confidence=0.99),
        NAME,
        replace(ROLL, confidence=0.5),
    )

    assert design_hash(shuffled) == design_hash(V1)
    assert canonicalize(shuffled) == canonicalize(V1)
    assert design_hash(left_out) == design_hash(given)


def test_a_format_on_a_column_that_is_not_a_date_means_nothing() -> None:
    assert design_hash((replace(ROLL, format="DD/MM/YYYY"),)) == design_hash((ROLL,))


@pytest.mark.parametrize(
    "changed",
    [
        replace(MARKS, source_name="Score"),
        replace(MARKS, meaning=Meaning.MAX_MARKS),
        replace(MARKS, type=DEC),
        replace(MARKS, can_be_empty=False),
        replace(MARKS, part_of_id=True),
        replace(MARKS, empty_values=("AB", "-")),
        replace(MARKS, empty_values=()),
        replace(DOB, format="DD/MM/YYYY"),
    ],
    ids=[
        "source_name",
        "meaning",
        "type",
        "can_be_empty",
        "part_of_id",
        "more empty_values",
        "no empty_values",
        "format",
    ],
)
def test_the_hash_changes_with_any_field_of_the_design(changed: Column) -> None:
    others = tuple(c for c in V1 if c.meaning is not changed.meaning and c.source_name != changed.source_name)

    assert design_hash((*others, changed)) != design_hash(V1)


def test_the_canonical_form_is_sorted_compact_json_with_format_only_on_dates() -> None:
    assert json.loads(canonical_json((MARKS, DOB))) == [
        {
            "can_be_empty": False,
            "empty_values": [],
            "format": "DD-MM-YYYY",
            "meaning": "date_of_birth",
            "part_of_id": False,
            "source_name": "DOB",
            "type": "date",
        },
        {
            "can_be_empty": True,
            "empty_values": ["AB"],
            "meaning": "marks",
            "part_of_id": False,
            "source_name": "Marks",
            "type": "integer",
        },
    ]
    assert " " not in canonical_json((MARKS,))
    assert len(design_hash(V1)) == 64


# -- change types -----------------------------------------------------------------------------------------------


def renamed(column: Column, name: str) -> Column:
    return replace(column, source_name=name)


CHANGES = [
    ("first version", None, V1, ChangeType.FIRST_VERSION, False),
    ("identical", V1, V1, None, False),
    ("identical but reordered", V1, tuple(reversed(V1)), None, False),
    ("a column added", V1, (*V1, HOUSE), ChangeType.COLUMN_ADDED, False),
    ("an ID column added", V1, (*V1, replace(HOUSE, part_of_id=True)), ChangeType.COLUMN_ADDED, True),
    ("an optional column removed", (*V1, HOUSE), V1, ChangeType.COLUMN_REMOVED, False),
    ("a required column removed", V1, (ROLL, NAME, MARKS), ChangeType.COLUMN_REMOVED, True),
    ("two columns removed", (*V1, HOUSE), (ROLL, NAME, DOB), ChangeType.COLUMN_REMOVED, False),
    ("a column renamed", V1, (ROLL, NAME, renamed(MARKS, "Score"), DOB), ChangeType.COLUMN_RENAMED, False),
    ("a required column renamed", V1, (ROLL, renamed(NAME, "Student"), MARKS, DOB), ChangeType.COLUMN_RENAMED, False),
    ("an ID column renamed", V1, (renamed(ROLL, "Adm_No"), NAME, MARKS, DOB), ChangeType.COLUMN_RENAMED, False),
    (
        "a rename that also changes its type",
        V1,
        (ROLL, NAME, replace(MARKS, source_name="Score", type=DEC), DOB),
        ChangeType.OTHER,
        True,
    ),
    (
        "a rename that also changes empty_values",
        V1,
        (ROLL, NAME, replace(MARKS, source_name="Score", empty_values=()), DOB),
        ChangeType.COLUMN_RENAMED,
        False,
    ),
    (
        "a rename that also changes can_be_empty",
        V1,
        (ROLL, replace(NAME, source_name="Student", can_be_empty=True), MARKS, DOB),
        ChangeType.COLUMN_RENAMED,
        False,
    ),
    (
        "a date renamed with a new format",
        V1,
        (ROLL, NAME, MARKS, replace(DOB, source_name="Birth_Date", format="DD/MM/YYYY")),
        ChangeType.COLUMN_RENAMED,
        False,
    ),
    (
        "a renamed column that leaves the ID",
        V1,
        (replace(ROLL, source_name="Adm_No", part_of_id=False), NAME, MARKS, DOB),
        ChangeType.COLUMN_RENAMED,
        True,
    ),
    (
        "a renamed column that joins the ID",
        V1,
        (ROLL, replace(NAME, source_name="Student", part_of_id=True), MARKS, DOB),
        ChangeType.COLUMN_RENAMED,
        True,
    ),
    (
        "a rename that also changes its meaning",
        V1,
        (ROLL, NAME, replace(MARKS, source_name="Score", meaning=Meaning.OTHER), DOB),
        ChangeType.OTHER,
        True,
    ),
    (
        "two columns renamed",
        V1,
        (ROLL, renamed(NAME, "Student"), renamed(MARKS, "Score"), DOB),
        ChangeType.OTHER,
        True,
    ),
    ("a type widened", V1, (ROLL, NAME, replace(MARKS, type=DEC), DOB), ChangeType.TYPE_WIDENED, False),
    ("a type narrowed", (ROLL, NAME, replace(MARKS, type=DEC), DOB), V1, ChangeType.OTHER, True),
    (
        "a type widened and another field changed",
        V1,
        (ROLL, NAME, replace(MARKS, type=DEC, empty_values=()), DOB),
        ChangeType.OTHER,
        True,
    ),
    ("integer to text", V1, (ROLL, NAME, replace(MARKS, type=TEXT), DOB), ChangeType.OTHER, True),
    ("a date's format changed", V1, (ROLL, NAME, MARKS, replace(DOB, format="DD/MM/YYYY")), ChangeType.OTHER, True),
    ("can_be_empty changed", V1, (ROLL, replace(NAME, can_be_empty=True), MARKS, DOB), ChangeType.OTHER, True),
    ("empty_values changed", V1, (ROLL, NAME, replace(MARKS, empty_values=()), DOB), ChangeType.OTHER, True),
    ("a column joins the ID", V1, (ROLL, replace(NAME, part_of_id=True), MARKS, DOB), ChangeType.OTHER, True),
    ("a column added and another removed", V1, (ROLL, NAME, MARKS, HOUSE), ChangeType.OTHER, True),
]


@pytest.mark.parametrize(
    ("previous", "new", "change_type", "needs_person"),
    [pytest.param(p, n, t, needs, id=name) for name, p, n, t, needs in CHANGES],
)
def test_change_type(
    previous: tuple[Column, ...] | None, new: tuple[Column, ...], change_type: ChangeType | None, needs_person: bool
) -> None:
    change = diff(previous, new)

    assert (change.change_type, change.needs_person) == (change_type, needs_person)
    assert bool(change.reasons) is needs_person


def test_first_version_never_needs_a_person_for_its_id() -> None:
    """A11: there is no earlier ID to change."""
    assert diff(None, V1) == Change(ChangeType.FIRST_VERSION, False, (), "First version: 4 columns; the ID is Roll_No.")


def test_a_removed_required_column_is_named() -> None:
    change = diff(V1, (ROLL, NAME, MARKS))

    assert change.reasons == ("it removes DOB, which could not be empty",)
    assert change.summary == "Removes DOB."  # what changes; why a person must approve is in `reasons`


def test_removing_an_id_column_names_the_old_and_new_id() -> None:
    attendance = (ROLL, replace(DOB, part_of_id=True))

    change = diff(attendance, (ROLL, DOB))

    assert change.change_type is ChangeType.OTHER
    assert change.reasons == (
        "the change is not one of the kinds that can be approved without a person (other)",
        "the ID changes from Roll_No + DOB to Roll_No",
    )
    assert change.summary == "Changes DOB: part_of_id from true to false."


def test_a_renamed_id_column_keeps_the_id() -> None:
    change = diff(V1, (renamed(ROLL, "Adm_No"), NAME, MARKS, DOB))

    assert change == Change(ChangeType.COLUMN_RENAMED, False, (), "Renames Roll_No to Adm_No.")


def test_a_rename_names_the_other_fields_it_changes_and_an_id_change_needs_a_person() -> None:
    """A8: a rename keeps its meaning and type; anything else it changes is in the summary, and taking the column out
    of the ID still changes the ID set."""
    change = diff(V1, (replace(ROLL, source_name="Adm_No", part_of_id=False), NAME, MARKS, DOB))

    assert change == Change(
        ChangeType.COLUMN_RENAMED,
        True,
        ("the ID changes from Roll_No to no ID",),
        "Renames Roll_No to Adm_No. Changes Adm_No: part_of_id from true to false.",
    )


def test_a_summary_lists_each_field_that_changed() -> None:
    change = diff(V1, (ROLL, NAME, replace(MARKS, type=TEXT, empty_values=(), can_be_empty=False), DOB))

    assert change.summary == (
        'Changes Marks: type from integer to text; can_be_empty from true to false; empty_values from ["AB"] to [].'
    )


def test_a_summary_names_added_and_removed_columns() -> None:
    change = diff(V1, (ROLL, NAME, DOB, HOUSE, replace(HOUSE, source_name="Club", meaning=Meaning.OTHER)))

    assert change.summary == "Adds House, Club. Removes Marks."


def test_an_id_with_no_columns_is_shown_as_such() -> None:
    change = diff((NAME,), (replace(NAME, part_of_id=True),))

    assert "the ID changes from no ID to Name" in change.reasons


# -- properties -------------------------------------------------------------------------------------------------


@st.composite
def designs(draw: st.DrawFn) -> tuple[Column, ...]:
    names = draw(st.lists(st.text(min_size=1, max_size=8), min_size=1, max_size=6, unique=True))
    meanings = draw(st.permutations(list(Meaning)))
    columns = []
    for name, meaning in zip(names, meanings, strict=False):
        column_type = draw(st.sampled_from(ColumnType))
        date_format = draw(st.sampled_from(DATE_FORMATS)) if column_type is DATE else draw(st.none())
        columns.append(
            Column(
                name,
                meaning,
                column_type,
                draw(st.booleans()),
                draw(st.booleans()),
                date_format,
                tuple(draw(st.lists(st.text(max_size=3), max_size=3))),
                draw(st.none() | st.floats(min_value=0, max_value=1)),
            )
        )
    return tuple(columns)


@given(designs())
def test_a_design_compared_with_itself_is_no_change(design: tuple[Column, ...]) -> None:
    assert diff(design, design) == Change(None, False, (), "Identical to the latest version: nothing changes.")


@given(designs(), st.randoms(use_true_random=False), st.floats(min_value=0, max_value=1))
def test_the_hash_ignores_column_order_and_confidence(
    design: tuple[Column, ...], random: object, confidence: float
) -> None:
    shuffled = [replace(column, confidence=confidence) for column in design]
    random.shuffle(shuffled)  # type: ignore[attr-defined]

    assert design_hash(shuffled) == design_hash(design)
    assert diff(design, shuffled).change_type is None
