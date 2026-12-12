"""POST /suggestions/{id}/approve: the order of errors, what blocks an approval, and what a successful one saves."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.api.conftest import GV, SR, add_rows, approve, check, col, key_headers, problem, suggest

# Roll numbers with leading zeros (a judgement check) that repeat across sections (a data check, while the ID is
# Roll alone): the shape of Green Valley's students, in four rows.
STUDENTS = [
    {"Roll": "001", "Section": "A", "Name": "Asha"},
    {"Roll": "002", "Section": "A", "Name": "Ravi"},
    {"Roll": "001", "Section": "B", "Name": "Meera"},
    {"Roll": "003", "Section": "B", "Name": "Kabir"},
]
DESIGN = [
    col("Roll", "student_id", "integer", pid=True),
    col("Section", "section"),
    col("Name", "student_name"),
]
FIXES: list[dict[str, Any]] = [{"source_name": "Roll", "type": "text"}, {"source_name": "Section", "part_of_id": True}]


@pytest.fixture
def needs_review(client: TestClient, make_dataset: Callable[..., str]) -> dict[str, Any]:
    result = suggest(client, make_dataset(STUDENTS), DESIGN)
    assert result["decision"] == "needs_review"
    return result


def versions(client: TestClient, dataset: str) -> list[dict[str, Any]]:
    response = client.get(f"/v1/tenants/{GV}/datasets/{dataset}/versions", headers=key_headers(GV))
    assert response.status_code == 200
    found: list[dict[str, Any]] = response.json()["versions"]
    return found


def get(client: TestClient, suggestion_id: str) -> dict[str, Any]:
    body: dict[str, Any] = client.get(f"/v1/tenants/{GV}/suggestions/{suggestion_id}", headers=key_headers(GV)).json()
    return body


def test_approving_with_fixes_saves_the_merged_design(client: TestClient, needs_review: dict[str, Any]) -> None:
    response = approve(client, needs_review["suggestion_id"], FIXES)

    assert response.status_code == 200, response.text
    done = response.json()
    assert (done["decision"], done["version"], done["change_type"]) == ("approved", 1, "first_version")
    assert check(done, "id_unique")["passed"]
    assert not [c for c in done["checks"] if c["check"] in ("type_cast", "leading_zeros")]  # Roll is text now
    assert get(client, needs_review["suggestion_id"]) == done

    detail = client.get(f"/v1/tenants/{GV}/datasets/{done['dataset']}/versions/1", headers=key_headers(GV)).json()
    assert [(c["source_name"], c["type"], c["part_of_id"]) for c in detail["columns"]] == [
        ("Roll", "text", True),
        ("Section", "text", True),
        ("Name", "text", False),
    ]
    assert all("confidence" not in c for c in detail["columns"])  # a version keeps no confidence (A9)


def test_a_person_accepts_judgement_checks(client: TestClient, make_dataset: Callable[..., str]) -> None:
    """leading_zeros still fails after the approval, and that is what the person accepted."""
    dataset = make_dataset([{"Roll": "001"}, {"Roll": "002"}])
    result = suggest(client, dataset, [col("Roll", "student_id", "integer", pid=True)])
    assert result["decision"] == "needs_review"

    done = approve(client, result["suggestion_id"]).json()

    assert (done["decision"], done["version"]) == ("approved", 1)
    assert not check(done, "leading_zeros", "Roll")["passed"]


def test_data_checks_that_still_fail_are_409_with_the_result(
    client: TestClient, needs_review: dict[str, Any], logs: Callable[[], list[dict[str, Any]]]
) -> None:
    """Fixing the type is not enough: Roll alone still repeats. Nothing is saved, and the attempt is logged."""
    suggestion_id = needs_review["suggestion_id"]

    found = problem(approve(client, suggestion_id, [{"source_name": "Roll", "type": "text"}]), 409, "approval_blocked")

    result = found["result"]
    assert (result["suggestion_id"], result["decision"], result["version"]) == (suggestion_id, "needs_review", None)
    assert not check(result, "id_unique")["passed"]
    assert not [c for c in result["checks"] if c["check"] == "leading_zeros"]  # the new design's checks
    assert "id_unique" in found["detail"]

    assert versions(client, needs_review["dataset"]) == []
    assert get(client, suggestion_id) == needs_review
    refused = [line for line in logs() if line["message"] == "approval refused"]
    assert [(line["suggestion_id"], line["failing_checks"]) for line in refused] == [(suggestion_id, ["id_unique"])]


def test_approving_twice_is_409(client: TestClient, needs_review: dict[str, Any]) -> None:
    suggestion_id = needs_review["suggestion_id"]
    assert approve(client, suggestion_id, FIXES).status_code == 200

    found = problem(approve(client, suggestion_id, FIXES), 409, "already_approved")

    assert "version 1" in found["detail"]
    assert len(versions(client, needs_review["dataset"])) == 1


def test_an_approved_suggestion_is_409_even_with_a_bad_body(
    client: TestClient, make_dataset: Callable[..., str]
) -> None:
    approved = suggest(client, make_dataset([{"Code": "A"}]), [col("Code", "student_id", pid=True)])
    assert approved["decision"] == "approved"

    problem(approve(client, approved["suggestion_id"], [{"source_name": "Nope"}]), 409, "already_approved")


@pytest.mark.parametrize(
    "suggestion_id", ["00000000-0000-0000-0000-000000000000", "not-a-uuid"], ids=["unknown", "not a UUID"]
)
def test_an_unknown_suggestion_is_404_even_with_a_bad_body(client: TestClient, suggestion_id: str) -> None:
    response = client.post(
        f"/v1/tenants/{GV}/suggestions/{suggestion_id}/approve", content=b"not json", headers=key_headers(GV)
    )

    problem(response, 404, "not_found")


def test_another_groups_suggestion_is_404(client: TestClient, make_dataset: Callable[..., str]) -> None:
    theirs = suggest(client, make_dataset(STUDENTS, tenant=SR), DESIGN, tenant=SR)

    problem(approve(client, theirs["suggestion_id"], FIXES), 404, "not_found")
    assert get(client, theirs["suggestion_id"])["type"].endswith("not_found")
    assert approve(client, theirs["suggestion_id"], FIXES, tenant=SR).status_code == 200


BAD_APPROVALS: dict[str, tuple[object, str]] = {
    "not JSON": (b"{", "body"),
    "a JSON list": ([], "body"),
    "approved_by not text": ({"approved_by": 7}, "body.approved_by"),
    "columns not a list": ({"columns": {"source_name": "Roll"}}, "body.columns"),
    "an override without source_name": ({"columns": [{"type": "text"}]}, "body.columns.0.source_name"),
    "an override naming no column": (
        {"columns": [{"source_name": "Nope", "type": "text"}]},
        "body.columns.0.source_name",
    ),
    "one column overridden twice": (
        {"columns": [{"source_name": "Roll", "type": "text"}, {"source_name": "Roll", "part_of_id": False}]},
        "body.columns.1.source_name",
    ),
    "an unknown type": ({"columns": [{"source_name": "Roll", "type": "number"}]}, "body.columns.0.type"),
    "a date left without a format": ({"columns": [{"source_name": "Name", "type": "date"}]}, "body.columns.2.format"),
    "a meaning another column has": (
        {"columns": [{"source_name": "Name", "meaning": "section"}]},
        "body.columns.2.meaning",
    ),
}


@pytest.mark.parametrize(("body", "path"), BAD_APPROVALS.values(), ids=BAD_APPROVALS.keys())
def test_bad_overrides_are_422(client: TestClient, needs_review: dict[str, Any], body: object, path: str) -> None:
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    response = client.post(
        f"/v1/tenants/{GV}/suggestions/{needs_review['suggestion_id']}/approve",
        content=content,
        headers={"content-type": "application/json", **key_headers(GV)},
    )

    found = problem(response, 422, "invalid_request" if isinstance(body, bytes) else "invalid_approval")
    assert found["errors"][0]["path"] == path
    assert get(client, needs_review["suggestion_id"])["decision"] == "needs_review"


def test_null_overrides_change_nothing(client: TestClient, make_dataset: Callable[..., str]) -> None:
    """A29: an override field set to null is left as suggested; approved_by and columns may be null too."""
    result = suggest(client, make_dataset([{"Roll": "001"}]), [col("Roll", "student_id", "integer", pid=True)])
    nulls = dict.fromkeys(("meaning", "type", "format", "can_be_empty", "part_of_id", "empty_values"))

    response = client.post(
        f"/v1/tenants/{GV}/suggestions/{result['suggestion_id']}/approve",
        json={"approved_by": None, "columns": [{"source_name": "Roll", **nulls}]},
        headers=key_headers(GV),
    )

    assert response.status_code == 200, response.text
    detail = client.get(f"/v1/tenants/{GV}/datasets/{result['dataset']}/versions/1", headers=key_headers(GV)).json()
    assert detail["columns"][0]["type"] == "integer"


def test_a_rejected_suggestion_can_be_approved_only_once_its_column_exists(
    client: TestClient, make_dataset: Callable[..., str], api_db: str
) -> None:
    """A29 (approving a rejected suggestion): the checks run again, so a column still absent is a 409; once rows with
    it arrive, the same approval succeeds."""
    dataset = make_dataset([{"Code": "A1"}])
    rejected = suggest(client, dataset, [col("Code", "student_id", pid=True), col("House", "house", empty=True)])
    assert rejected["decision"] == "rejected"

    problem(approve(client, rejected["suggestion_id"]), 409, "approval_blocked")
    add_rows(api_db, GV, dataset, [("more.csv", 1, {"Code": "A2", "House": "Red"})])
    done = approve(client, rejected["suggestion_id"])

    assert done.status_code == 200, done.text
    assert done.json()["decision"] == "approved"
