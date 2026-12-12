"""GET .../rows through HTTP: typed values with every digit kept, keyset paging, the default version, and every
422, 404 and 409 in the contract's order."""

from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.domain.cursors import RejectedCursor, RowsCursor, encode_cursor
from tests.api.conftest import GV, SR, add_rows, build, col, problem, read, save_version

ROLL = col("Roll", "student_id", pid=True)
BIG = "12345678901234567890.123456789"


@pytest.fixture
def typed(client: TestClient, make_dataset: Callable[..., str]) -> tuple[str, int]:
    dataset = make_dataset(
        [
            {"Roll": "1", "Marks": f" {BIG} ", "Max": "100", "Present": "Yes", "On": "05-jul-2026", "Note": " hi "},
            {"Roll": "2", "Marks": "-0.50", "Max": "0078", "Present": "n", "On": "29-Feb-2028", "Note": "  "},
            {"Roll": "3", "Marks": "7"},
        ]
    )
    columns = [
        ROLL,
        col("Marks", "marks", "decimal"),
        col("Max", "max_marks", "integer", empty=True),
        col("Present", "attendance_status", "boolean", empty=True),
        col("On", "exam_date", "date", empty=True, format="DD-Mon-YYYY"),
        col("Note", "remarks", empty=True),
    ]
    version = save_version(client, dataset, columns)
    build(client, dataset, version)
    return dataset, version


def test_rows_are_typed_and_exact(client: TestClient, typed: tuple[str, int]) -> None:
    dataset, version = typed

    response = read(client, dataset, version=version)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert f'"marks":{BIG}' in response.text  # the digits PostgreSQL wrote, never through a float
    body = json.loads(response.text, parse_float=Decimal)
    assert body == {
        "dataset": dataset,
        "version": version,
        "next_cursor": None,
        "rows": [
            {
                "source_file": "test.csv",
                "source_row": 1,
                "student_id": "1",
                "marks": Decimal(BIG),
                "max_marks": 100,
                "attendance_status": True,
                "exam_date": "2026-07-05",
                "remarks": "hi",
            },
            {
                "source_file": "test.csv",
                "source_row": 2,
                "student_id": "2",
                "marks": Decimal("-0.50"),
                "max_marks": 78,
                "attendance_status": False,
                "exam_date": "2028-02-29",
                "remarks": None,
            },
            {
                "source_file": "test.csv",
                "source_row": 3,
                "student_id": "3",
                "marks": Decimal(7),
                "max_marks": None,
                "attendance_status": None,
                "exam_date": None,
                "remarks": None,
            },
        ],
    }
    in_order = ["source_file", "source_row", "student_id", "marks", "max_marks", "attendance_status", "exam_date"]
    assert all(list(row) == [*in_order, "remarks"] for row in body["rows"])  # the design's order


def all_pages(client: TestClient, dataset: str, **query: Any) -> list[dict[str, Any]]:
    pages, cursor = [], None
    while True:
        response = read(client, dataset, cursor=cursor, **query)
        assert response.status_code == 200, response.text
        pages.append(response.json())
        cursor = pages[-1]["next_cursor"]
        if cursor is None:
            return pages


def test_pages_follow_the_cursor_to_the_end(client: TestClient, make_dataset: Callable[..., str], api_db: str) -> None:
    dataset = make_dataset([("b.csv", 1, {"Roll": "4"}), ("B.csv", 2, {"Roll": "3"}), ("a.csv", 9, {"Roll": "1"})])
    version = save_version(client, dataset, [ROLL])
    add_rows(api_db, GV, dataset, [("B.csv", 2, {"Roll": "2"})])  # the same (file, row) twice: told apart by raw id
    build(client, dataset, version)

    pages = all_pages(client, dataset, version=version, limit=1)

    assert [[row["student_id"] for row in page["rows"]] for page in pages] == [["3"], ["2"], ["1"], ["4"]]
    assert [page["next_cursor"] is None for page in pages] == [False, False, False, True]


def test_limit_outside_1_to_1000_is_422(client: TestClient, typed: tuple[str, int]) -> None:
    dataset, version = typed
    for limit in (0, -1, 1001, "ten"):
        body = problem(read(client, dataset, version=version, limit=limit), 422, "invalid_request")
        assert [error["path"] for error in body["errors"]] == ["query.limit"]
    assert read(client, dataset, version=version, limit=1000).status_code == 200


def test_unbuilt_version_is_409_not_built(client: TestClient, make_dataset: Callable[..., str]) -> None:
    dataset = make_dataset([{"Roll": "1"}])
    version = save_version(client, dataset, [ROLL])

    assert problem(read(client, dataset, version=version), 409, "not_built")["detail"].startswith(
        f"Version {version} of dataset"
    )
    problem(read(client, dataset), 409, "not_built")  # and no version is built, so there is no default either


def test_a_dataset_with_raw_rows_but_no_version_is_409_unless_a_version_is_named(
    client: TestClient, make_dataset: Callable[..., str]
) -> None:
    dataset = make_dataset([{"Roll": "1"}])
    problem(read(client, dataset), 409, "not_built")
    problem(read(client, dataset, version=1), 404, "not_found")


@pytest.mark.parametrize(
    ("dataset", "version"),
    [
        pytest.param("nothing_here", None, id="unknown dataset"),
        pytest.param("nothing_here", 1, id="unknown dataset, with a version"),
        pytest.param("Not-A-Name", None, id="a name the contract's pattern refuses"),
        pytest.param(None, 99, id="unknown version"),
    ],
)
def test_unknown_dataset_or_version_is_404(
    client: TestClient, typed: tuple[str, int], dataset: str | None, version: int | None
) -> None:
    problem(read(client, dataset or typed[0], version=version), 404, "not_found")


def test_another_tenant_reads_nothing(client: TestClient, typed: tuple[str, int]) -> None:
    dataset, version = typed
    problem(read(client, dataset, version=version, tenant=SR), 404, "not_found")
    problem(read(client, dataset, tenant=SR), 404, "not_found")


def test_cursor_for_another_version_is_422(client: TestClient, typed: tuple[str, int]) -> None:
    dataset, version = typed
    cursor = encode_cursor(RowsCursor(dataset, version + 1, "test.csv", 1, 1))
    body = problem(read(client, dataset, version=version, cursor=cursor), 422, "invalid_cursor")
    assert f"version {version + 1}" in body["detail"]


def test_a_cursor_for_another_dataset_is_422(client: TestClient, typed: tuple[str, int]) -> None:
    """Another dataset's real cursor, with the same version number: refused, not used to page this dataset."""
    dataset, version = typed
    elsewhere = encode_cursor(RowsCursor("students", version, "test.csv", 1, 1))
    assert (
        read(
            client, dataset, version=version, cursor=encode_cursor(RowsCursor(dataset, version, "a", 1, 1))
        ).status_code
        == 200
    )

    body = problem(read(client, dataset, version=version, cursor=elsewhere), 422, "invalid_cursor")
    assert "another dataset" in body["detail"]
    problem(read(client, dataset, cursor=elsewhere), 422, "invalid_cursor")


@pytest.mark.parametrize(
    "cursor",
    [
        pytest.param("garbage", id="not a cursor"),
        pytest.param(
            encode_cursor(RejectedCursor("nothing_here", 1, "test.csv", 1, 1, "Roll")), id="a /rejected cursor"
        ),
        pytest.param(encode_cursor(RowsCursor("students", 1, "test.csv", 1, 1)), id="another dataset's cursor"),
        pytest.param("x" * 5000, id="far too long"),
    ],
)
def test_a_bad_cursor_is_422_before_anything_is_looked_up(client: TestClient, cursor: str) -> None:
    problem(read(client, "nothing_here", cursor=cursor), 422, "invalid_cursor")


def test_a_cursor_keeps_reading_its_version_when_the_default_moves(
    client: TestClient, make_dataset: Callable[..., str]
) -> None:
    dataset = make_dataset([{"Roll": "1", "House": "Red"}, {"Roll": "2", "House": "Blue"}])
    v1 = save_version(client, dataset, [ROLL])
    build(client, dataset, v1)
    first = read(client, dataset, limit=1).json()
    v2 = save_version(client, dataset, [ROLL, col("House", "house")])
    build(client, dataset, v2)

    rest = read(client, dataset, limit=1, cursor=first["next_cursor"]).json()

    assert (first["version"], rest["version"]) == (v1, v1)
    assert rest["rows"] == [{"source_file": "test.csv", "source_row": 2, "student_id": "2"}]
    assert read(client, dataset).json()["version"] == v2  # without a cursor, the default is the newest build
