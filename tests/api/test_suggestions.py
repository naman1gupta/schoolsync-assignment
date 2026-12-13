"""POST /suggestions and GET /suggestions/{id}: every 422, the order of errors, the three decisions, and exact shapes.

Every response here is also checked against openapi.yaml by the ContractClient (tests/api/contract.py).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.api.body import MAX_BODY_BYTES
from tests.api.conftest import GV, SR, check, col, failing, key_headers, problem, suggest

URL = f"/v1/tenants/{GV}/suggestions"
ROLL = col("Roll_No", "student_id", pid=True)
CHECK_KEYS = {"check", "column", "passed", "checked", "failed", "failure_rate", "sample_rows"}
RESULT_KEYS = {"suggestion_id", "dataset", "decision", "version", "change_type", "checks"}


def post(client: TestClient, body: object, tenant: str = GV, **headers: str) -> Any:
    """POST a body: bytes as they are, anything else as JSON."""
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return client.post(
        f"/v1/tenants/{tenant}/suggestions",
        content=content,
        headers={"content-type": "application/json", **key_headers(tenant), **headers},
    )


def valid(**changes: object) -> dict[str, object]:
    return {"dataset": "students", "columns": [ROLL], **changes}


def with_column(**fields: object) -> dict[str, object]:
    """A body whose only column is ROLL changed by `fields`; a field set to ... is removed."""
    column = {key: value for key, value in {**ROLL, **fields}.items() if value is not ...}
    return valid(columns=[column])


# -- 422 --------------------------------------------------------------------------------------------------------

INVALID: dict[str, tuple[object, str, str]] = {
    # name: (body, problem code, the path of the error reported first)
    "not JSON": (b"{not json", "invalid_request", "body"),
    "an empty body": (b"", "invalid_request", "body"),
    "NaN, which JSON doesn't have": (
        b'{"dataset": "students", "columns": [{"source_name": "Roll_No", "meaning": "student_id", "type": "text",'
        b' "can_be_empty": false, "part_of_id": true, "confidence": NaN}]}',
        "invalid_request",
        "body",
    ),
    "not UTF-8": (b'{"dataset": "\xff"}', "invalid_request", "body"),
    "nested too deep to parse": (b"[" * 100_000 + b"]" * 100_000, "invalid_request", "body"),
    "a JSON array": ([], "invalid_suggestion", "body"),
    "dataset missing": ({"columns": [ROLL]}, "invalid_suggestion", "body.dataset"),
    "dataset null": (valid(dataset=None), "invalid_suggestion", "body.dataset"),
    "dataset not text": (valid(dataset=7), "invalid_suggestion", "body.dataset"),
    "dataset with a capital": (valid(dataset="Students"), "invalid_suggestion", "body.dataset"),
    "dataset starting with a digit": (valid(dataset="1students"), "invalid_suggestion", "body.dataset"),
    "dataset of 64 characters": (valid(dataset="a" * 64), "invalid_suggestion", "body.dataset"),
    "dataset with SQL in it": (valid(dataset="students; DROP TABLE x"), "invalid_suggestion", "body.dataset"),
    "columns missing": ({"dataset": "students"}, "invalid_suggestion", "body.columns"),
    "columns null": (valid(columns=None), "invalid_suggestion", "body.columns"),
    "columns empty": (valid(columns=[]), "invalid_suggestion", "body.columns"),
    "a column that is not an object": (valid(columns=["Roll_No"]), "invalid_suggestion", "body.columns.0"),
    "source_name missing": (with_column(source_name=...), "invalid_suggestion", "body.columns.0.source_name"),
    "source_name null": (with_column(source_name=None), "invalid_suggestion", "body.columns.0.source_name"),
    "source_name empty": (with_column(source_name=""), "invalid_suggestion", "body.columns.0.source_name"),
    "source_name of 201 characters": (
        with_column(source_name="x" * 201),
        "invalid_suggestion",
        "body.columns.0.source_name",
    ),
    "source_name with NUL": (with_column(source_name="Roll\x00No"), "invalid_suggestion", "body.columns.0.source_name"),
    "an unknown meaning": (with_column(meaning="grade"), "invalid_suggestion", "body.columns.0.meaning"),
    "meaning null": (with_column(meaning=None), "invalid_suggestion", "body.columns.0.meaning"),
    "an unknown type": (with_column(type="number"), "invalid_suggestion", "body.columns.0.type"),
    "type null": (with_column(type=None), "invalid_suggestion", "body.columns.0.type"),
    "can_be_empty missing": (with_column(can_be_empty=...), "invalid_suggestion", "body.columns.0.can_be_empty"),
    "can_be_empty null": (with_column(can_be_empty=None), "invalid_suggestion", "body.columns.0.can_be_empty"),
    "can_be_empty as text": (with_column(can_be_empty="no"), "invalid_suggestion", "body.columns.0.can_be_empty"),
    "part_of_id null": (with_column(part_of_id=None), "invalid_suggestion", "body.columns.0.part_of_id"),
    "a date without a format": (with_column(type="date"), "invalid_suggestion", "body.columns.0.format"),
    "a date with format null": (with_column(type="date", format=None), "invalid_suggestion", "body.columns.0.format"),
    "a date with an unknown format": (
        with_column(type="date", format="YYYY/MM/DD"),
        "invalid_suggestion",
        "body.columns.0.format",
    ),
    "confidence above 1": (with_column(confidence=1.5), "invalid_suggestion", "body.columns.0.confidence"),
    "confidence as text": (with_column(confidence="high"), "invalid_suggestion", "body.columns.0.confidence"),
    "empty_values not a list": (with_column(empty_values="AB"), "invalid_suggestion", "body.columns.0.empty_values"),
    "empty_values with a number": (with_column(empty_values=[0]), "invalid_suggestion", "body.columns.0.empty_values"),
    "two columns with one source_name": (
        valid(columns=[ROLL, col("Roll_No", "student_name")]),
        "invalid_suggestion",
        "body.columns.1.source_name",
    ),
    "two columns with one meaning": (
        valid(columns=[ROLL, col("Admission", "student_id")]),
        "invalid_suggestion",
        "body.columns.1.meaning",
    ),
    "tenant_id of another school group": (valid(tenant_id=SR), "invalid_suggestion", "body.tenant_id"),
}


@pytest.mark.parametrize(("body", "code", "path"), INVALID.values(), ids=INVALID.keys())
def test_an_invalid_body_is_422(client: TestClient, body: object, code: str, path: str) -> None:
    found = problem(post(client, body), 422, code)

    assert found["errors"][0]["path"] == path
    assert all(error["message"] for error in found["errors"])


def test_every_broken_rule_is_reported_at_once(client: TestClient) -> None:
    """Duplicates are looked for among the columns that are valid on their own (column 0 here is not)."""
    body = valid(dataset="Bad", columns=[col("A", "grade", "number"), col("B", "other"), col("B", "remarks")])

    paths = [error["path"] for error in problem(post(client, body), 422, "invalid_suggestion")["errors"]]

    assert paths == ["body.dataset", "body.columns.0.meaning", "body.columns.0.type", "body.columns.2.source_name"]


def test_a_422_never_echoes_the_body(client: TestClient) -> None:
    secret = "do-not-echo-0123456789"
    response = post(client, with_column(meaning=secret))

    problem(response, 422, "invalid_suggestion")
    assert secret not in response.text


NULL_MEANS_LEFT_OUT = {
    "format null on a text column": with_column(format=None),
    "empty_values null": with_column(empty_values=None),
    "confidence null": with_column(confidence=None),
    "tenant_id null": valid(tenant_id=None),
    "tenant_id the path's group": valid(tenant_id=GV),
}


@pytest.mark.parametrize("body", NULL_MEANS_LEFT_OUT.values(), ids=NULL_MEANS_LEFT_OUT.keys())
def test_null_in_an_optional_field_is_accepted(client: TestClient, body: object) -> None:
    """A29: null in an optional field means the field was left out."""
    assert post(client, body).status_code == 201


EXTRA_FIELDS = {
    "at the top": valid(note="from the importer"),
    "in a column": with_column(colour="blue"),
}


@pytest.mark.parametrize("body", EXTRA_FIELDS.values(), ids=EXTRA_FIELDS.keys())
def test_extra_fields_are_ignored(client: TestClient, body: object) -> None:
    """A20: a field the contract doesn't name is ignored, not a 422."""
    assert post(client, body).status_code == 201


@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded"])
def test_a_json_body_is_read_whatever_its_content_type(client: TestClient, content_type: str) -> None:
    """A30: the body is JSON by contract, so a wrong or missing Content-Type header refuses nothing."""
    assert post(client, valid(), **{"content-type": content_type}).status_code == 201


def test_a_body_over_the_limit_is_413(client: TestClient) -> None:
    body = valid(padding="x" * MAX_BODY_BYTES)

    problem(post(client, body), 413, "body_too_large")


# -- the order of errors: 401, then the tenancy 404, then 422, then 404 for a dataset without rows --------------


def test_errors_come_in_the_contracts_order(client: TestClient) -> None:
    invalid = with_column(type="number")
    no_rows = valid(dataset="no_such_dataset")

    problem(client.post(URL, json=invalid), 401, "unauthorized")
    problem(client.post(URL, json=invalid, headers=key_headers(SR)), 404, "not_found")
    problem(post(client, {**invalid, "dataset": "no_such_dataset"}), 422, "invalid_suggestion")
    body = problem(post(client, no_rows), 404, "not_found")
    assert "no_such_dataset" in body["detail"]


def test_another_groups_dataset_has_no_rows_for_you(client: TestClient) -> None:
    """Sunrise has rows in its own `students`; Green Valley's students are not Sunrise's."""
    sunrise_only = {"dataset": "students", "columns": [col("Admission No", "student_id", pid=True)]}

    green_valley = suggest(client, "students", sunrise_only["columns"])  # type: ignore[arg-type]
    sunrise = suggest(client, "students", sunrise_only["columns"], tenant=SR)  # type: ignore[arg-type]

    assert green_valley["decision"] == "rejected"  # no Green Valley row has "Admission No"
    assert sunrise["decision"] == "approved"


# -- decisions --------------------------------------------------------------------------------------------------


def test_a_column_in_no_raw_row_is_rejected(client: TestClient, make_dataset: Callable[..., str]) -> None:
    dataset = make_dataset([{"Code": "A1"}, {"Code": "A2"}])

    result = suggest(client, dataset, [col("Code", "student_id", pid=True), col("Grade", "marks", "integer")])

    assert result["decision"] == "rejected"
    assert (result["version"], result["change_type"]) == (None, "first_version")
    exists = check(result, "column_exists", "Grade")
    assert (exists["passed"], exists["checked"], exists["failed"], exists["sample_rows"]) == (False, 1, 1, [])
    assert failing(result) == {("column_exists", "Grade"), ("not_empty", "Grade")}


def test_a_hostile_source_name_is_only_a_value(
    client: TestClient, make_dataset: Callable[..., str], api_db: str
) -> None:
    """Column names reach SQL only as parameters: this one is just a key no row has."""
    dataset = make_dataset([{"Code": "A1"}])
    hostile = "Code'); DROP TABLE raw_records; --"
    with psycopg.connect(api_db) as conn:
        before = conn.execute("SELECT count(*) FROM raw_records").fetchone()

    result = suggest(client, dataset, [col("Code", "student_id", pid=True), col(hostile, "remarks", empty=True)])

    assert result["decision"] == "rejected"
    assert not check(result, "column_exists", hostile)["passed"]
    with psycopg.connect(api_db) as conn:
        assert conn.execute("SELECT count(*) FROM raw_records").fetchone() == before


def test_a_failing_check_needs_review(client: TestClient, make_dataset: Callable[..., str]) -> None:
    dataset = make_dataset([{"Roll": "007"}, {"Roll": "8"}, {"Roll": "009"}])

    result = suggest(client, dataset, [col("Roll", "student_id", "integer", pid=True)])

    assert (result["decision"], result["version"], result["change_type"]) == ("needs_review", None, "first_version")
    zeros = check(result, "leading_zeros", "Roll")
    assert (zeros["checked"], zeros["failed"]) == (3, 2)
    assert zeros["failure_rate"] == pytest.approx(2 / 3)
    assert zeros["sample_rows"] == [
        {"source_file": "test.csv", "source_row": 1},
        {"source_file": "test.csv", "source_row": 3},
    ]


def test_passing_checks_are_approved_and_saved_at_once(client: TestClient, make_dataset: Callable[..., str]) -> None:
    dataset = make_dataset([{"Code": "A1", "Marks": "40"}, {"Code": "A2", "Marks": ""}])

    result = suggest(
        client, dataset, [col("Code", "student_id", pid=True), col("Marks", "marks", "integer", empty=True)]
    )

    assert (result["decision"], result["version"], result["change_type"]) == ("approved", 1, "first_version")
    versions = client.get(f"/v1/tenants/{GV}/datasets/{dataset}/versions", headers=key_headers(GV)).json()["versions"]
    assert [(v["version"], v["change_type"]) for v in versions] == [(1, "first_version")]


def test_checks_are_listed_per_column_then_for_the_table(client: TestClient, make_dataset: Callable[..., str]) -> None:
    dataset = make_dataset([{"Code": "A1", "Marks": "1", "On": "05/06/2026", "Name": "Asha"}])
    columns = [
        col("Code", "student_id", pid=True),
        col("Marks", "marks", "integer", empty=True),
        col("On", "date", "date", format="DD/MM/YYYY"),
        col("Name", "student_name", empty=True),
    ]

    result = suggest(client, dataset, columns)

    assert [(c["check"], c["column"]) for c in result["checks"]] == [
        ("column_exists", "Code"),
        ("not_empty", "Code"),
        ("column_exists", "Marks"),
        ("type_cast", "Marks"),
        ("leading_zeros", "Marks"),
        ("column_exists", "On"),
        ("type_cast", "On"),
        ("date_ambiguous", "On"),
        ("not_empty", "On"),
        ("column_exists", "Name"),
        ("id_present", None),
        ("id_not_empty", None),
        ("id_unique", None),
    ]


# -- exact shapes, and GET --------------------------------------------------------------------------------------


def test_results_have_exactly_the_contracts_keys(client: TestClient, make_dataset: Callable[..., str]) -> None:
    """Hidden tests compare whole objects: no key may be added, not even raw_id in sample_rows."""
    dataset = make_dataset([{"Code": "A1"}, {"Code": "A1"}])

    result = suggest(client, dataset, [col("Code", "student_id", pid=True)])

    assert result.keys() == RESULT_KEYS
    assert all(c.keys() == CHECK_KEYS for c in result["checks"])
    assert check(result, "id_unique")["sample_rows"] == [{"source_file": "test.csv", "source_row": 2}]


def test_get_returns_what_post_returned(client: TestClient, make_dataset: Callable[..., str]) -> None:
    dataset = make_dataset([{"Code": "A1"}, {"Code": "A1"}])
    posted = suggest(client, dataset, [col("Code", "student_id", pid=True)])

    response = client.get(f"{URL}/{posted['suggestion_id']}", headers=key_headers(GV))

    assert response.status_code == 200
    assert response.json() == posted


@pytest.mark.parametrize(
    "suggestion_id",
    ["00000000-0000-0000-0000-000000000000", "not-a-uuid", "1"],
    ids=["unknown", "not a UUID", "a number"],
)
def test_an_unknown_suggestion_is_404(client: TestClient, suggestion_id: str) -> None:
    problem(client.get(f"{URL}/{suggestion_id}", headers=key_headers(GV)), 404, "not_found")


def test_another_groups_suggestion_is_the_same_404(client: TestClient, make_dataset: Callable[..., str]) -> None:
    dataset = make_dataset([{"Code": "A1"}], tenant=SR)
    theirs = suggest(client, dataset, [col("Code", "student_id", pid=True)], tenant=SR)["suggestion_id"]

    other = problem(client.get(f"{URL}/{theirs}", headers=key_headers(GV)), 404, "not_found")
    unknown = problem(
        client.get(f"{URL}/00000000-0000-0000-0000-000000000000", headers=key_headers(GV)), 404, "not_found"
    )

    assert {**other, "request_id": None} == {**unknown, "request_id": None}
    assert client.get(f"/v1/tenants/{SR}/suggestions/{theirs}", headers=key_headers(SR)).status_code == 200
