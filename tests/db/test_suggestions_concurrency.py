"""Suggestions and approvals against a real database, at the same moment: version numbers never skip or repeat, every
change type is worked out against the true predecessor, one suggestion is approved once, and check runs are kept.

The service functions are called directly from threads (each takes its own pooled connection), as concurrent requests
would call them.
"""

from __future__ import annotations

import json
import random
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.api.problem_codes import PROBLEM_CODES
from app.config import Settings
from app.db.pool import open_pool
from app.domain.design import Approval, Suggestion, columns_from_json, parse_approval, parse_suggestion
from app.domain.versioning import design_hash, diff
from app.schemas import SuggestionResult
from app.services import suggestions as service
from app.services.errors import ServiceError

GV = "green_valley"
DATASET = "marks"
# Every column is unique, so any one of them can be the ID.
ROWS = [
    {"Code": f"S{i}", "House": f"H{i}", "Marks": str(i), "Remarks": f"R{i}", "Room": str(100 + i)} for i in range(1, 11)
]
OPTIONAL = [
    ("House", "house", "text"),
    ("Marks", "marks", "integer"),
    ("Remarks", "remarks", "text"),
    ("Room", "room", "text"),
]


def column(source: str, meaning: str, typ: str = "text", empty: bool = True, pid: bool = False) -> dict[str, Any]:
    return {"source_name": source, "meaning": meaning, "type": typ, "can_be_empty": empty, "part_of_id": pid}


def nested(k: int) -> list[dict[str, Any]]:
    """Code (the ID) and the first k optional columns. Any two of these differ only by optional columns added or
    removed, so every one is approved at once, whatever the latest version is."""
    return [column("Code", "student_id", empty=False, pid=True), *(column(*spec) for spec in OPTIONAL[:k])]


def body(columns: Sequence[dict[str, Any]], dataset: str = DATASET) -> Suggestion:
    """A suggestion as the route hands it to the service: parsed (through JSON, as a client would send it)."""
    return parse_suggestion(json.loads(json.dumps({"dataset": dataset, "columns": list(columns)})), GV)


def approval_by(person: str) -> Approval:
    return parse_approval({"approved_by": person})


@pytest.fixture
def pool(migrated_db: str) -> Iterator[ConnectionPool]:
    with psycopg.connect(migrated_db, autocommit=True) as conn, conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)"
            " VALUES (%s, %s, %s, %s, %s)",
            [(GV, DATASET, "m.csv", i, Jsonb(row)) for i, row in enumerate(ROWS, 1)],
        )
    connections = open_pool(Settings(_env_file=None, database_url=migrated_db, db_pool_max=20))
    try:
        yield connections
    finally:
        connections.close()


def saved_versions(url: str, dataset: str = DATASET) -> list[tuple[int, str, list[Any], str]]:
    with psycopg.connect(url) as conn:
        rows = conn.execute(
            """
            SELECT v.version, v.change_type, v.columns, v.design_hash
              FROM schema_versions v JOIN datasets d USING (dataset_id)
             WHERE d.tenant_id = %s AND d.name = %s
             ORDER BY v.version
            """,
            (GV, dataset),
        ).fetchall()
    return [(r[0], r[1], r[2], r[3]) for r in rows]


def assert_a_true_chain(url: str) -> list[tuple[int, str, list[Any], str]]:
    """Versions are 1..n with no gap, and each one's change type is the diff from the version just before it."""
    saved = saved_versions(url)
    assert [version for version, *_ in saved] == list(range(1, len(saved) + 1))
    previous = None
    for _, change_type, columns, _ in saved:
        current = columns_from_json(columns)
        assert change_type == diff(previous, current).change_type
        previous = current
    return saved


def in_parallel(calls: Sequence[Callable[[], SuggestionResult]]) -> list[SuggestionResult | ServiceError]:
    """Start every call at the same moment, each on its own thread; a ServiceError it raises is its result."""
    barrier = threading.Barrier(len(calls))

    def run(call: Callable[[], SuggestionResult]) -> SuggestionResult | ServiceError:
        barrier.wait()
        try:
            return call()
        except ServiceError as error:
            return error

    with ThreadPoolExecutor(len(calls)) as executor:
        return list(executor.map(run, calls))


def test_concurrent_suggestions_never_skip_or_repeat_a_version(pool: ConnectionPool, migrated_db: str) -> None:
    rng = random.Random(20261212)  # noqa: S311  (reproducible test data, not security)
    designs = [nested(rng.randrange(len(OPTIONAL) + 1)) for _ in range(48)]

    results = in_parallel([lambda d=d: service.create(pool, GV, body(d)) for d in designs])  # type: ignore[misc]

    assert all(isinstance(r, SuggestionResult) and r.decision == "approved" for r in results)
    saved = assert_a_true_chain(migrated_db)
    created = sorted((r.version, r.change_type) for r in results if isinstance(r, SuggestionResult) and r.change_type)
    assert created == [(version, change_type) for version, change_type, *_ in saved]
    hashes = {version: digest for version, _, _, digest in saved}
    for design, result in zip(designs, results, strict=True):
        assert isinstance(result, SuggestionResult)
        assert result.version is not None
        assert hashes[result.version] == design_hash(columns_from_json(design))


def waiting_for_the_dataset_lock(url: str) -> int:
    with psycopg.connect(url) as conn:
        row = conn.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted").fetchone()
    return int(row[0]) if row else 0


def test_two_designs_at_the_same_moment_each_compare_with_their_true_predecessor(
    pool: ConnectionPool, migrated_db: str
) -> None:
    """Both requests finish their checks while this test holds the dataset lock, so both are waiting to save. Whichever
    saves second must compare with the version the first just saved, not with version 1 they both saw earlier."""
    service.create(pool, GV, body(nested(0)))  # version 1: Code
    with psycopg.connect(migrated_db) as holder:
        dataset_id = holder.execute("SELECT dataset_id FROM datasets WHERE name = %s", (DATASET,)).fetchone()
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (dataset_id[0] if dataset_id else None,))
        with ThreadPoolExecutor(2) as executor:
            futures = [executor.submit(service.create, pool, GV, body(nested(k))) for k in (1, 2)]
            deadline = time.monotonic() + 10
            while waiting_for_the_dataset_lock(migrated_db) < 2:
                assert time.monotonic() < deadline, "the two requests never reached the dataset lock"
                time.sleep(0.02)
            holder.commit()  # releases the lock: the two requests now save one after the other
            results = [future.result() for future in futures]

    saved = assert_a_true_chain(migrated_db)
    assert [change_type for _, change_type, *_ in saved] in (
        ["first_version", "column_added", "column_added"],  # Code+House saved first, then Code+House+Marks
        ["first_version", "column_added", "column_removed"],  # Code+House+Marks first, then Code+House
    )
    assert sorted(r.version or 0 for r in results) == [2, 3]


def needs_review(pool: ConnectionPool, columns: Sequence[dict[str, Any]]) -> SuggestionResult:
    result = service.create(pool, GV, body(columns))
    assert result.decision == "needs_review", result
    return result


def test_one_suggestion_approved_twice_at_once_is_saved_once(pool: ConnectionPool, migrated_db: str) -> None:
    service.create(pool, GV, body(nested(1)))
    id_change = [column("Code", "student_id", empty=False), column("House", "house", pid=True)]
    suggestion_id = needs_review(pool, id_change).suggestion_id
    approval = approval_by("tests")

    results = in_parallel([lambda: service.approve(pool, GV, suggestion_id, approval)] * 4)

    approved = [r for r in results if isinstance(r, SuggestionResult)]
    refused = [r for r in results if isinstance(r, ServiceError)]
    assert [(r.decision, r.version) for r in approved] == [("approved", 2)]
    assert [(PROBLEM_CODES[e.code].status, e.code) for e in refused] == [(409, "already_approved")] * 3
    assert len(assert_a_true_chain(migrated_db)) == 2


def test_different_approvals_at_once_keep_a_true_chain(pool: ConnectionPool, migrated_db: str) -> None:
    """Each waits for a person (the ID moves to another column), so each approval saves a version."""
    service.create(pool, GV, body(nested(4)))
    pending = [
        needs_review(
            pool, [column("Code", "student_id", empty=False), *(column(*s, pid=s[0] == moved) for s in OPTIONAL)]
        )
        for moved in ("House", "Remarks", "Room")
    ]
    approval = approval_by("tests")

    results = in_parallel([lambda p=p: service.approve(pool, GV, p.suggestion_id, approval) for p in pending])  # type: ignore[misc]

    assert sorted(r.version or 0 for r in results if isinstance(r, SuggestionResult)) == [2, 3, 4]
    assert len(assert_a_true_chain(migrated_db)) == 4


def failures_by_run(url: str, suggestion_id: str) -> dict[int, list[tuple[Any, ...]]]:
    with psycopg.connect(url) as conn:
        rows = conn.execute(
            """
            SELECT run, check_index, check_name, column_name, source_file, source_row, raw_id, value
              FROM check_failures WHERE suggestion_id = %s
             ORDER BY run, check_index, source_file, source_row, raw_id
            """,
            (suggestion_id,),
        ).fetchall()
    runs: dict[int, list[tuple[Any, ...]]] = {}
    for row in rows:
        runs.setdefault(row[0], []).append(tuple(row[1:]))
    return runs


def test_each_check_run_keeps_its_own_failures(pool: ConnectionPool, migrated_db: str) -> None:
    """Run 1 is stored with the suggestion; a successful approval adds run 2 and leaves run 1 exactly as it was."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)"
            " SELECT %s, 'rolls', 'r.csv', n, jsonb_build_object('Roll', lpad(n::text, 3, '0'))"
            "   FROM generate_series(1, 5) n",
            (GV,),
        )
    rolls = [column("Roll", "student_id", "integer", empty=False, pid=True)]
    suggestion = service.create(pool, GV, body(rolls, dataset="rolls"))
    assert suggestion.decision == "needs_review"
    run_1 = failures_by_run(migrated_db, suggestion.suggestion_id)
    assert list(run_1) == [1]
    assert [(f[1], f[4], f[6]) for f in run_1[1]] == [("leading_zeros", n, f"00{n}") for n in range(1, 6)]

    done = service.approve(pool, GV, suggestion.suggestion_id, approval_by("tests"))

    assert done.decision == "approved"
    runs = failures_by_run(migrated_db, suggestion.suggestion_id)
    assert runs[1] == run_1[1]
    assert [(f[1], f[4]) for f in runs[2]] == [("leading_zeros", n) for n in range(1, 6)]
    with psycopg.connect(migrated_db) as conn:
        row = conn.execute(
            "SELECT run, approved_by FROM suggestions WHERE suggestion_id = %s", (suggestion.suggestion_id,)
        )
        assert row.fetchone() == (2, "tests")
