"""Versions through the API: every change type, the changes that need a person, an identical design, version detail,
and the term 2 story replayed with the real seed suggestions on a few rows each."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.config import ROOT
from tests.api.conftest import GV, SR, approve, col, key_headers, problem, suggest

ROWS = [{"Code": f"S{i}", "Marks": str(40 + i), "House": "Red", "Remarks": "ok", "Room": "1"} for i in range(1, 6)]
CODE = col("Code", "student_id", pid=True)
MARKS = col("Marks", "marks", "integer", empty=True)
HOUSE = col("House", "house", empty=True)


def versions_url(dataset: str, tenant: str = GV) -> str:
    return f"/v1/tenants/{tenant}/datasets/{dataset}/versions"


def saved(client: TestClient, dataset: str, tenant: str = GV) -> list[tuple[int, str]]:
    body = client.get(versions_url(dataset, tenant), headers=key_headers(tenant)).json()
    assert all(v.keys() == {"version", "change_type", "created_at"} for v in body["versions"])
    return [(v["version"], v["change_type"]) for v in body["versions"]]


def detail(client: TestClient, dataset: str, version: int, tenant: str = GV) -> dict[str, Any]:
    response = client.get(f"{versions_url(dataset, tenant)}/{version}", headers=key_headers(tenant))
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


@pytest.fixture
def first(client: TestClient, make_dataset: Callable[..., str]) -> str:
    """A dataset whose version 1 is Code (the ID), Marks (integer, optional) and House (optional)."""
    dataset = make_dataset(ROWS)
    result = suggest(client, dataset, [CODE, MARKS, HOUSE])
    assert (result["decision"], result["version"], result["change_type"]) == ("approved", 1, "first_version")
    return dataset


APPROVED_AT_ONCE = {
    "column_added": [CODE, MARKS, HOUSE, col("Remarks", "remarks", empty=True)],
    "column_removed": [CODE, MARKS],  # House could be empty, so removing it needs no person
    "column_renamed": [CODE, MARKS, col("Room", "house", empty=True)],  # House -> Room, alike in every other field
    "type_widened": [CODE, col("Marks", "marks", "decimal", empty=True), HOUSE],
}


@pytest.mark.parametrize(("change_type", "columns"), APPROVED_AT_ONCE.items(), ids=APPROVED_AT_ONCE.keys())
def test_changes_that_need_no_person_are_approved(
    client: TestClient, first: str, change_type: str, columns: list[dict[str, Any]]
) -> None:
    result = suggest(client, first, columns)

    assert (result["decision"], result["version"], result["change_type"]) == ("approved", 2, change_type)
    assert saved(client, first) == [(1, "first_version"), (2, change_type)]
    assert detail(client, first, 2)["change_type"] == change_type


NEEDS_A_PERSON = {
    "other: a field changed": ("other", [CODE, col("Marks", "marks", "integer", empty=False), HOUSE]),
    "other: decimal back to integer is not a widening": ("other", [CODE, MARKS, col("House", "house", "text")]),
    "other: the ID changes": ("other", [col("Code", "student_id"), col("Marks", "marks", "integer", pid=True), HOUSE]),
}


@pytest.mark.parametrize(("change_type", "columns"), NEEDS_A_PERSON.values(), ids=NEEDS_A_PERSON.keys())
def test_changes_that_need_a_person_wait_for_one(
    client: TestClient, first: str, change_type: str, columns: list[dict[str, Any]]
) -> None:
    result = suggest(client, first, columns)

    assert (result["decision"], result["version"], result["change_type"]) == ("needs_review", None, change_type)
    assert not [c for c in result["checks"] if not c["passed"]]  # the checks pass: the change alone needs a person
    assert saved(client, first) == [(1, "first_version")]

    done = approve(client, result["suggestion_id"]).json()
    assert (done["decision"], done["version"], done["change_type"]) == ("approved", 2, change_type)


def test_removing_a_required_column_needs_a_person(client: TestClient, make_dataset: Callable[..., str]) -> None:
    dataset = make_dataset(ROWS)
    suggest(client, dataset, [CODE, col("Marks", "marks", "integer")])

    result = suggest(client, dataset, [CODE])

    assert (result["decision"], result["version"], result["change_type"]) == ("needs_review", None, "column_removed")
    assert not [c for c in result["checks"] if not c["passed"]]
    done = approve(client, result["suggestion_id"]).json()
    assert (done["decision"], done["version"], done["change_type"]) == ("approved", 2, "column_removed")


def test_why_a_person_was_needed_is_stored_logged_and_shown_once_approved(
    client: TestClient, make_dataset: Callable[..., str], api_db: str, logs: Callable[[], list[dict[str, Any]]]
) -> None:
    """The result keeps the contract's six keys; the reasons go to the suggestion row, the log line, and, once a
    person approves, the version's `changes`."""
    dataset = make_dataset([{"Code": f"S{n}", "Marks": f"0{n}"} for n in range(1, 4)])
    suggest(client, dataset, [CODE, col("Marks", "marks", "text")])
    reasons = [
        "leading_zeros on Marks: 3 of 3 values have a leading zero that a number would drop",
        "the change is not one of the kinds that can be approved without a person (other)",
    ]

    result = suggest(client, dataset, [CODE, col("Marks", "marks", "integer")])

    assert result.keys() == {"suggestion_id", "dataset", "decision", "version", "change_type", "checks"}
    checked = [line for line in logs() if line["message"] == "suggestion checked"]
    assert checked[-1]["review_reasons"] == reasons
    with psycopg.connect(api_db) as conn:
        stored = conn.execute(
            "SELECT review_reasons FROM suggestions WHERE suggestion_id = %s", (result["suggestion_id"],)
        ).fetchone()
    assert stored == (reasons,)

    assert approve(client, result["suggestion_id"]).status_code == 200

    assert detail(client, dataset, 2)["changes"] == (
        "Changes Marks: type from text to integer. Approved by tests, accepting: " + "; ".join(reasons) + "."
    )
    approved = [line for line in logs() if line["message"] == "suggestion approved"]
    assert approved[-1]["accepted"] == reasons


def test_renaming_an_id_column_keeps_the_id(client: TestClient, make_dataset: Callable[..., str]) -> None:
    dataset = make_dataset([{"Code": "S1", "Admission": "S1"}, {"Code": "S2", "Admission": "S2"}])
    suggest(client, dataset, [CODE])

    result = suggest(client, dataset, [col("Admission", "student_id", pid=True)])

    assert (result["decision"], result["version"], result["change_type"]) == ("approved", 2, "column_renamed")


def test_the_same_design_again_is_the_same_version(client: TestClient, first: str) -> None:
    """Brief rule 8: column order and confidence are not part of the design (A9)."""
    reordered = [{**HOUSE, "confidence": 0.1}, MARKS, {**CODE, "confidence": None}]

    again = suggest(client, first, reordered)

    assert (again["decision"], again["version"], again["change_type"]) == ("approved", 1, None)
    assert saved(client, first) == [(1, "first_version")]


def test_going_back_to_an_older_design_is_a_new_version(client: TestClient, first: str) -> None:
    """A10: only the latest version counts as identical, so v1's design after v2 is v3."""
    suggest(client, first, APPROVED_AT_ONCE["column_added"])

    back = suggest(client, first, [CODE, MARKS, HOUSE])

    assert (back["decision"], back["version"], back["change_type"]) == ("approved", 3, "column_removed")
    assert saved(client, first) == [(1, "first_version"), (2, "column_added"), (3, "column_removed")]


def test_detail_keeps_the_suggestions_column_order_and_only_the_design(
    client: TestClient, make_dataset: Callable[..., str]
) -> None:
    """A9: columns in the order the suggestion gave them; no confidence; format only on a date column."""
    dataset = make_dataset(ROWS)
    suggest(client, dataset, [{**HOUSE, "format": "DD/MM/YYYY", "confidence": 0.4}, MARKS, CODE])

    columns = detail(client, dataset, 1)["columns"]

    assert [column["source_name"] for column in columns] == ["House", "Marks", "Code"]
    assert all("confidence" not in column and "format" not in column for column in columns)


def test_version_detail_is_the_saved_design_and_what_changed(client: TestClient, first: str) -> None:
    suggest(client, first, APPROVED_AT_ONCE["column_added"])

    one, two = detail(client, first, 1), detail(client, first, 2)

    assert one.keys() == {"dataset", "version", "change_type", "columns", "created_at", "changes"}
    assert (two["dataset"], two["version"], two["change_type"]) == (first, 2, "column_added")
    assert two["columns"][-1] == {
        "source_name": "Remarks",
        "meaning": "remarks",
        "type": "text",
        "can_be_empty": True,
        "part_of_id": False,
        "empty_values": [],
    }
    assert two["changes"] == "Adds Remarks."
    assert one["changes"].startswith("First version: 3 columns")


@pytest.mark.parametrize(
    ("dataset", "version"),
    [("students", 9), ("no_such_dataset", 1), ("Bad%00Name", 1)],
    ids=["version", "dataset", "NUL"],
)
def test_an_unknown_version_is_404(client: TestClient, dataset: str, version: int) -> None:
    problem(client.get(f"{versions_url(dataset)}/{version}", headers=key_headers(GV)), 404, "not_found")


def test_a_version_that_is_not_a_number_is_422(client: TestClient) -> None:
    problem(client.get(f"{versions_url('students')}/latest", headers=key_headers(GV)), 422, "invalid_request")


def test_another_groups_version_is_404(client: TestClient, make_dataset: Callable[..., str]) -> None:
    dataset = make_dataset(ROWS, tenant=SR)
    suggest(client, dataset, [CODE], tenant=SR)

    assert detail(client, dataset, 1, tenant=SR)["version"] == 1
    problem(client.get(f"{versions_url(dataset, SR)}/1", headers=key_headers(GV)), 404, "not_found")
    problem(client.get(f"{versions_url(dataset)}/1", headers=key_headers(GV)), 404, "not_found")


# -- term 2, replayed with the real seed suggestions ---------------------------------------------------------------
# The public term 2 tests need the term 1 versions that the public build and join tests save, so they can only run
# end to end once those exist. These run the same designs, term 1 then term 2, on a few rows with the same columns.

TERM1_FIXES: dict[
    tuple[str, str], list[dict[str, Any]]
] = {  # tests/public/conftest.py, as a person would approve term 1
    ("green_valley", "students"): [
        {"source_name": "Roll_No", "type": "text"},
        {"source_name": "Section", "part_of_id": True},
    ],
    ("green_valley", "exam_marks"): [
        {"source_name": "Marks", "empty_values": ["AB"]},
        {"source_name": "Subject", "part_of_id": True},
        {"source_name": "Exam", "part_of_id": True},
    ],
}
TERM_ROWS: dict[tuple[str, str], list[dict[str, str | None]]] = {
    ("green_valley", "exam_marks"): [
        {"Roll_No": "0001", "Subject": "Maths", "Exam": "T1", "Marks": "45", "Max_Marks": "50"},
        {"Roll_No": "0001", "Subject": "Science", "Exam": "T1", "Marks": "AB", "Max_Marks": "50"},
        {"Roll_No": "0002", "Subject": "Maths", "Exam": "T1", "Marks": "38", "Max_Marks": "50"},
    ],
    ("green_valley", "students"): [
        {"Roll_No": "0001", "Name": "Asha", "Class": "5", "Section": "A", "Date_of_Birth": "14/02/2015",
         "Admission_Date": "", "House": "Red"},
        {"Roll_No": "0001", "Name": "Ravi", "Class": "5", "Section": "B", "Date_of_Birth": "03/11/2015",
         "Admission_Date": "15/06/2021", "House": "Blue"},
    ],
    ("sunrise", "students"): [
        {"Admission No": "SR1", "Student Name": "Meera", "Std": "LKG", "Div": "A", "DOB": "25-07-2020"},
        {"Admission No": "SR2", "Student Name": "Kabir", "Std": "1", "Div": "B", "DOB": "05-07-2019"},
    ],
    ("sunrise", "attendance"): [
        {"Admission No": "SR1", "Att_Date": "15-06-2026", "Present?": "Y"},
        {"Admission No": "SR1", "Att_Date": "16-06-2026", "Present?": "N"},
    ],
}  # fmt: skip


def seed_design(term: int, tenant: str, dataset: str) -> list[dict[str, Any]]:
    columns: list[dict[str, Any]] = json.loads(
        (ROOT / "suggestions" / f"term_{term}" / f"{tenant}_{dataset}.json").read_text()
    )["columns"]
    return columns


@pytest.fixture
def term1(client: TestClient, make_dataset: Callable[..., str]) -> Callable[[str, str], str]:
    """Save the term 1 design of a seed table on a few rows, approving it as tests/public does; returns the dataset."""

    def save(tenant: str, dataset: str) -> str:
        name = make_dataset(TERM_ROWS[(tenant, dataset)], tenant=tenant)
        result = suggest(client, name, seed_design(1, tenant, dataset), tenant=tenant)
        if result["decision"] == "needs_review":
            response = approve(client, result["suggestion_id"], TERM1_FIXES.get((tenant, dataset), []), tenant=tenant)
            assert response.status_code == 200, response.text
            result = response.json()
        assert (result["decision"], result["version"]) == ("approved", 1), result
        return name

    return save


def test_term2_gv_marks_widen_to_decimal(client: TestClient, term1: Callable[[str, str], str]) -> None:
    dataset = term1(GV, "exam_marks")

    result = suggest(client, dataset, seed_design(2, GV, "exam_marks"))

    assert (result["decision"], result["version"], result["change_type"]) == ("approved", 2, "type_widened")


def test_term2_gv_students_add_house(client: TestClient, term1: Callable[[str, str], str]) -> None:
    dataset = term1(GV, "students")

    result = suggest(client, dataset, seed_design(2, GV, "students"))

    assert (result["decision"], result["version"], result["change_type"]) == ("approved", 2, "column_added")


def test_term2_sunrise_dropping_a_required_column_needs_a_person(
    client: TestClient, term1: Callable[[str, str], str]
) -> None:
    dataset = term1(SR, "students")

    result = suggest(client, dataset, seed_design(2, SR, "students"), tenant=SR)
    assert (result["decision"], result["version"], result["change_type"]) == ("needs_review", None, "column_removed")

    done = approve(client, result["suggestion_id"], tenant=SR).json()
    assert (done["decision"], done["version"], done["change_type"]) == ("approved", 2, "column_removed")


def test_term2_sunrise_attendance_id_change_needs_a_person_and_its_id_repeats(
    client: TestClient, term1: Callable[[str, str], str]
) -> None:
    dataset = term1(SR, "attendance")

    result = suggest(client, dataset, seed_design(2, SR, "attendance"), tenant=SR)

    assert (result["decision"], result["change_type"]) == ("needs_review", "other")
    assert [(c["check"], c["failed"]) for c in result["checks"] if not c["passed"]] == [("id_unique", 1)]
    problem(approve(client, result["suggestion_id"], tenant=SR), 409, "approval_blocked")
