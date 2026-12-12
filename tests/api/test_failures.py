"""GET /suggestions/{id}/failures (additive, docs/api-notes.md section 2): every failing value of one check run.

Ordered by the check's place in the result, then source_file (C collation: "B.csv" sorts before "a.csv"), source_row,
raw id; filtered by check and column; paged with a cursor that pins the check run.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import app_settings
from app.domain.cursors import FailuresCursor, RowsCursor, encode_cursor
from tests.api.conftest import GV, SR, approve, col, key_headers, problem, suggest

ROWS = [
    ("b.csv", 1, {"Code": "S1", "Marks": "x"}),  # type_cast; and its Code repeats a.csv row 1 (id_unique)
    ("a.csv", 2, {"Code": "S2", "Marks": "007"}),  # leading_zeros
    ("B.csv", 1, {"Code": "S3", "Marks": "y"}),  # type_cast
    ("a.csv", 1, {"Code": "S1", "Marks": "08"}),  # leading_zeros
]
DESIGN = [col("Code", "student_id", pid=True), col("Marks", "marks", "integer", empty=True)]
EVERY_FAILURE = [
    ("type_cast", "Marks", "B.csv", 1, "y"),
    ("type_cast", "Marks", "b.csv", 1, "x"),
    ("leading_zeros", "Marks", "a.csv", 1, "08"),
    ("leading_zeros", "Marks", "a.csv", 2, "007"),
    ("id_unique", None, "b.csv", 1, '["S1"]'),
]


@pytest.fixture
def suggestion(client: TestClient, make_dataset: Callable[..., str]) -> str:
    result = suggest(client, make_dataset(ROWS), DESIGN)
    assert result["decision"] == "needs_review"
    return str(result["suggestion_id"])


def page(client: TestClient, suggestion_id: str, tenant: str = GV, **params: Any) -> Any:
    return client.get(
        f"/v1/tenants/{tenant}/suggestions/{suggestion_id}/failures", params=params, headers=key_headers(tenant)
    )


def items(body: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [(i["check"], i["column"], i["source_file"], i["source_row"], i["value"]) for i in body["items"]]


def every_page(client: TestClient, suggestion_id: str, **params: Any) -> list[dict[str, Any]]:
    pages, cursor = [], None
    while True:
        response = page(client, suggestion_id, **params, **({"cursor": cursor} if cursor else {}))
        assert response.status_code == 200, response.text
        pages.append(response.json())
        cursor = pages[-1]["next_cursor"]
        if cursor is None:
            return pages


def test_every_failing_value_in_order(client: TestClient, suggestion: str) -> None:
    body = page(client, suggestion).json()

    assert (body["suggestion_id"], body["run"], body["next_cursor"]) == (suggestion, 1, None)
    assert items(body) == EVERY_FAILURE
    assert all(item.keys() == {"check", "column", "source_file", "source_row", "value"} for item in body["items"])


COUNTS = [
    {"check": "type_cast", "column": "Marks", "failed": 2, "stored": 2, "capped": False},
    {"check": "leading_zeros", "column": "Marks", "failed": 2, "stored": 2, "capped": False},
    {"check": "id_unique", "column": None, "failed": 1, "stored": 1, "capped": False},
]


def test_every_page_counts_each_failing_check(client: TestClient, suggestion: str) -> None:
    """checks: every failing check the filters select, on every page, with how many values it stored (A1)."""
    first, second = every_page(client, suggestion, limit=3)

    assert first["checks"] == second["checks"] == COUNTS
    assert page(client, suggestion, check="leading_zeros").json()["checks"] == [COUNTS[1]]
    assert page(client, suggestion, column="Marks").json()["checks"] == COUNTS[:2]


def test_a_check_past_the_store_limit_says_it_was_capped(
    client: TestClient, app: FastAPI, make_dataset: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAILURES_STORED_PER_CHECK=1: each check stores its lowest failing value; the result's counts stay exact."""
    limited = app.state.settings.model_copy(update={"failures_stored_per_check": 1})
    monkeypatch.setitem(app.dependency_overrides, app_settings, lambda: limited)
    result = suggest(client, make_dataset(ROWS), DESIGN)

    body = page(client, result["suggestion_id"]).json()

    assert body["checks"] == [
        {"check": "type_cast", "column": "Marks", "failed": 2, "stored": 1, "capped": True},
        {"check": "leading_zeros", "column": "Marks", "failed": 2, "stored": 1, "capped": True},
        COUNTS[2],
    ]
    assert items(body) == [EVERY_FAILURE[0], EVERY_FAILURE[2], EVERY_FAILURE[4]]
    assert [c["failed"] for c in result["checks"] if c["check"] in ("type_cast", "leading_zeros")] == [2, 2]


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"check": "type_cast"}, EVERY_FAILURE[:2]),
        ({"column": "Marks"}, EVERY_FAILURE[:4]),
        ({"check": "leading_zeros", "column": "Marks"}, EVERY_FAILURE[2:4]),
        ({"check": "id_unique", "column": "Marks"}, []),
        ({"check": "not_empty"}, []),
        ({"column": "Nope"}, []),
    ],
    ids=["check", "column", "check and column", "a table check has no column", "a passing check", "unknown column"],
)
def test_filters(client: TestClient, suggestion: str, params: dict[str, str], expected: list[tuple[Any, ...]]) -> None:
    assert items(page(client, suggestion, **params).json()) == expected


@pytest.mark.parametrize("limit", [1, 2, 4, 5], ids=lambda n: f"limit {n}")
def test_pages_join_up_to_the_whole_list(client: TestClient, suggestion: str, limit: int) -> None:
    pages = every_page(client, suggestion, limit=limit)

    assert [len(p["items"]) for p in pages] == [len(EVERY_FAILURE[i : i + limit]) for i in range(0, 5, limit)]
    assert [item for p in pages for item in items(p)] == EVERY_FAILURE


def test_paging_keeps_the_filter(client: TestClient, suggestion: str) -> None:
    pages = every_page(client, suggestion, check="leading_zeros", limit=1)

    assert [items(p) for p in pages] == [[EVERY_FAILURE[2]], [EVERY_FAILURE[3]]]


def test_a_cursor_pins_its_check_run(client: TestClient, make_dataset: Callable[..., str]) -> None:
    """Runs are append-only: after an approval (run 2), a cursor from run 1 still pages run 1 to its end."""
    rows = [{"Code": f"S{i}", "Marks": "x" if i % 2 else "007"} for i in range(1, 5)]
    suggestion_id = suggest(client, make_dataset(rows), DESIGN)["suggestion_id"]
    first = page(client, suggestion_id, limit=2).json()
    assert (first["run"], len(first["items"])) == (1, 2)

    done = approve(client, suggestion_id, [{"source_name": "Marks", "type": "text"}])
    assert done.status_code == 200, done.text

    rest = page(client, suggestion_id, limit=10, cursor=first["next_cursor"]).json()
    assert (rest["run"], len(rest["items"]), rest["next_cursor"]) == (1, 2, None)
    latest = page(client, suggestion_id).json()
    assert (latest["run"], latest["items"]) == (2, [])  # Marks is text now: nothing fails


OTHER_SUGGESTION = "00000000-0000-4000-8000-000000000000"
BAD_REQUESTS: dict[str, tuple[Callable[[str], dict[str, Any]], str]] = {
    "an unknown check": (lambda _: {"check": "spelling"}, "invalid_request"),
    "limit 0": (lambda _: {"limit": 0}, "invalid_request"),
    "limit 1001": (lambda _: {"limit": 1001}, "invalid_request"),
    "a column with NUL": (lambda _: {"column": "Ma\x00rks"}, "invalid_request"),
    "a garbage cursor": (lambda _: {"cursor": "not-a-cursor"}, "invalid_cursor"),
    "a /rows cursor": (lambda _: {"cursor": encode_cursor(RowsCursor("t", 1, "a.csv", 1, 1))}, "invalid_cursor"),
    "a cursor for a run that doesn't exist": (
        lambda sid: {"cursor": encode_cursor(FailuresCursor(sid, 2, 0, "a.csv", 1, 1))},
        "invalid_cursor",
    ),
    "another suggestion's cursor": (
        lambda _: {"cursor": encode_cursor(FailuresCursor(OTHER_SUGGESTION, 1, 0, "a.csv", 1, 1))},
        "invalid_cursor",
    ),
}


@pytest.mark.parametrize(("params", "code"), BAD_REQUESTS.values(), ids=BAD_REQUESTS.keys())
def test_a_bad_request_is_422(
    client: TestClient, suggestion: str, params: Callable[[str], dict[str, Any]], code: str
) -> None:
    problem(page(client, suggestion, **params(suggestion)), 422, code)


def test_another_suggestions_cursor_is_422_even_with_the_same_run(
    client: TestClient, make_dataset: Callable[..., str]
) -> None:
    """Two suggestions on run 1: the first's cursor must not page the second's failures."""
    first, second = (suggest(client, make_dataset(ROWS), DESIGN)["suggestion_id"] for _ in range(2))
    cursor = page(client, first, limit=1).json()["next_cursor"]
    assert cursor
    assert page(client, first, cursor=cursor).status_code == 200

    body = problem(page(client, second, cursor=cursor), 422, "invalid_cursor")
    assert "another suggestion" in body["detail"]


def test_an_unknown_or_another_groups_suggestion_is_404(client: TestClient, suggestion: str) -> None:
    problem(page(client, "00000000-0000-0000-0000-000000000000"), 404, "not_found")
    problem(page(client, "not-a-uuid"), 404, "not_found")
    problem(page(client, suggestion, tenant=SR), 404, "not_found")


DATE = col("Date", "date", "date", format="DD/MM/YYYY")


@pytest.mark.parametrize(
    ("dates", "stored"),
    [
        pytest.param(["06/07/2026", "13/07/2026", "31/02/2026"], ["31/02/2026"], id="the order is settled"),
        pytest.param(
            ["06/07/2026", "07/07/2026", "31/02/2026"], ["31/02/2026", "06/07/2026", "07/07/2026"], id="it isn't"
        ),
    ],
)
def test_ambiguous_dates_are_listed_only_when_their_check_fails(
    client: TestClient, make_dataset: Callable[..., str], dates: list[str], stored: list[str]
) -> None:
    """A34: a bad date is listed whether type_cast passes or not; an ambiguous one only when date_ambiguous fails."""
    rows = [{"Code": f"S{n}", "Date": day} for n, day in enumerate(dates, 1)]
    result = suggest(client, make_dataset(rows), [col("Code", "student_id", pid=True), DATE])

    listed = [item["value"] for body in every_page(client, str(result["suggestion_id"])) for item in body["items"]]

    assert listed == stored
