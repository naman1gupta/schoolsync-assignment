"""GET .../rejected through HTTP: order, raw values, paging inside a row and across duplicate_id items, and errors."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.domain.cursors import RejectedCursor, RowsCursor, encode_cursor
from tests.api.conftest import GV, SR, add_rows, build, col, problem, read, save_version

ROLL = col("Roll", "student_id", pid=True)
MARKS = col("Marks", "marks", "integer")
MAX = col("Max", "max_marks", "integer", empty=True)

EXPECTED = [
    {"source_file": "a.csv", "source_row": 1, "column": None, "value": None, "reason": "duplicate_id"},
    {"source_file": "a.csv", "source_row": 2, "column": "Marks", "value": " 1x ", "reason": "cannot_convert"},
    {"source_file": "a.csv", "source_row": 2, "column": "Max", "value": "many", "reason": "cannot_convert"},
    {"source_file": "a.csv", "source_row": 2, "column": "Roll", "value": None, "reason": "empty_not_allowed"},
    {"source_file": "a.csv", "source_row": 3, "column": "Marks", "value": "\t", "reason": "empty_not_allowed"},
    {"source_file": "b.csv", "source_row": 1, "column": None, "value": None, "reason": "duplicate_id"},
]


@pytest.fixture
def rejecting(client: TestClient, make_dataset: Callable[..., str], api_db: str) -> tuple[str, int]:
    dataset = make_dataset([("a.csv", 1, {"Roll": "1", "Marks": "1", "Max": "2"})])
    version = save_version(client, dataset, [ROLL, MARKS, MAX])
    add_rows(
        api_db,
        GV,
        dataset,
        [
            # ID 1 again, twice. In C order "B.csv" comes before "a.csv" and "b.csv" (uppercase first), so B.csv
            # row 1 keeps the ID and the first row loaded, a.csv row 1, becomes a duplicate.
            ("b.csv", 1, {"Roll": "1", "Marks": "5"}),
            ("B.csv", 1, {"Roll": "1", "Marks": "6"}),
            ("a.csv", 2, {"Marks": " 1x ", "Max": "many"}),  # three bad values in one row
            ("a.csv", 3, {"Roll": "9", "Marks": "\t"}),
        ],
    )
    job = build(client, dataset, version)
    assert (job["rows_received"], job["rows_loaded"], job["rows_rejected"]) == (5, 1, 4)
    return dataset, version


def all_items(client: TestClient, dataset: str, version: int, limit: int) -> list[dict[str, Any]]:
    items, cursor = [], None
    while True:
        response = read(client, dataset, "rejected", version=version, limit=limit, cursor=cursor)
        assert response.status_code == 200, response.text
        page = response.json()
        assert (page["dataset"], page["version"]) == (dataset, version)
        items += page["items"]
        cursor = page["next_cursor"]
        if cursor is None:
            return items


def test_items_are_ordered_and_carry_the_raw_value(client: TestClient, rejecting: tuple[str, int]) -> None:
    dataset, version = rejecting
    assert all_items(client, dataset, version, limit=1000) == EXPECTED


@pytest.mark.parametrize("limit", [1, 2, 4])
def test_pages_split_inside_a_row_and_after_a_duplicate_without_skipping(
    client: TestClient, rejecting: tuple[str, int], limit: int
) -> None:
    dataset, version = rejecting
    assert all_items(client, dataset, version, limit=limit) == EXPECTED


def test_version_is_required(client: TestClient, rejecting: tuple[str, int]) -> None:
    body = problem(read(client, rejecting[0], "rejected"), 422, "invalid_request")
    assert [error["path"] for error in body["errors"]] == ["query.version"]


def test_an_unbuilt_version_is_409_not_built(client: TestClient, make_dataset: Callable[..., str]) -> None:
    dataset = make_dataset([{"Roll": "1"}])
    version = save_version(client, dataset, [ROLL])
    problem(read(client, dataset, "rejected", version=version), 409, "not_built")


@pytest.mark.parametrize(
    ("dataset", "version"),
    [
        pytest.param("nothing_here", 1, id="unknown dataset"),
        pytest.param("Not-A-Name", 1, id="a name the contract's pattern refuses"),
        pytest.param(None, 99, id="unknown version"),
    ],
)
def test_unknown_dataset_or_version_is_404(
    client: TestClient, rejecting: tuple[str, int], dataset: str | None, version: int
) -> None:
    problem(read(client, dataset or rejecting[0], "rejected", version=version), 404, "not_found")


def test_another_tenant_reads_nothing(client: TestClient, rejecting: tuple[str, int]) -> None:
    dataset, version = rejecting
    problem(read(client, dataset, "rejected", version=version, tenant=SR), 404, "not_found")


@pytest.mark.parametrize(
    "cursor",
    [
        pytest.param(encode_cursor(RowsCursor("nothing_here", 1, "a.csv", 1, 1)), id="a /rows cursor"),
        pytest.param(
            encode_cursor(RejectedCursor("nothing_here", 2, "a.csv", 1, 1, None)), id="another version's cursor"
        ),
        pytest.param(encode_cursor(RejectedCursor("students", 1, "a.csv", 1, 1, None)), id="another dataset's cursor"),
        pytest.param("%%%", id="not a cursor"),
    ],
)
def test_a_bad_cursor_is_422(client: TestClient, cursor: str) -> None:
    problem(read(client, "nothing_here", "rejected", version=1, cursor=cursor), 422, "invalid_cursor")
