"""app.db.raw_records.stream_rows (one ordered SELECT, only the design's keys, a server-side cursor), and the dataset
lock's guard."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from app.db import datasets
from app.db.raw_records import StreamStats, stream_params, stream_query, stream_rows
from app.domain.checks import RawRow, RowRef

GV, SR = "green_valley", "sunrise"


def insert(conn: psycopg.Connection, rows: list[tuple[str, str, str, int, dict[str, Any]]]) -> list[int]:
    ids = []
    for tenant, dataset, source_file, source_row, data in rows:
        row = conn.execute(
            "INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)"
            " VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (tenant, dataset, source_file, source_row, Jsonb(data)),
        ).fetchone()
        assert row is not None
        ids.append(int(row[0]))
    return ids


def test_rows_come_in_check_order_with_only_the_present_keys(conn: psycopg.Connection) -> None:
    """C order ("B.csv" before "a.csv"), raw id breaking a tie; a JSON null is present (None), a missing key absent.
    Keys outside the design never leave the database, and other datasets and school groups are never read."""
    ids = insert(
        conn,
        [
            (GV, "marks", "a.csv", 2, {"Code": "S2", "Marks": None, "Secret": "x"}),
            (GV, "marks", "B.csv", 1, {"Code": "S1", "Marks": "40"}),
            (GV, "marks", "a.csv", 2, {"Code": "S2b"}),
            (GV, "marks", "a.csv", 1, {"Marks": 7}),
            (GV, "other", "a.csv", 1, {"Code": "X"}),
            (SR, "marks", "a.csv", 1, {"Code": "Y"}),
        ],
    )

    with conn.transaction():
        rows = list(stream_rows(conn, GV, "marks", ["Code", "Marks"], batch=2))

    assert rows == [
        RawRow(RowRef("B.csv", 1, ids[1]), {"Code": "S1", "Marks": "40"}),
        RawRow(RowRef("a.csv", 1, ids[3]), {"Marks": "7"}),  # ->> gives a JSON number's text
        RawRow(RowRef("a.csv", 2, ids[0]), {"Code": "S2", "Marks": None}),
        RawRow(RowRef("a.csv", 2, ids[2]), {"Code": "S2b"}),
    ]


def test_hostile_keys_are_parameters(conn: psycopg.Connection) -> None:
    insert(conn, [(GV, "marks", "a.csv", 1, {"a'); DROP TABLE raw_records; --": "v", "%s": "w"})])

    with conn.transaction():
        rows = list(stream_rows(conn, GV, "marks", ["a'); DROP TABLE raw_records; --", "%s"]))

    assert [row.values for row in rows] == [{"a'); DROP TABLE raw_records; --": "v", "%s": "w"}]
    assert conn.execute("SELECT count(*) FROM raw_records").fetchone() == (1,)


def test_stats_count_rows_and_database_time(conn: psycopg.Connection) -> None:
    insert(conn, [(GV, "marks", "a.csv", n, {"Code": str(n)}) for n in range(1, 8)])
    stats = StreamStats()

    with conn.transaction():
        assert sum(1 for _ in stream_rows(conn, GV, "marks", ["Code"], stats, batch=3)) == 7

    assert stats.rows == 7
    assert stats.fetch_s > 0


def plan_nodes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    return [plan, *(node for child in plan.get("Plans", []) for node in plan_nodes(child))]


def test_the_stream_index_gives_the_order_without_a_sort(conn: psycopg.Connection) -> None:
    """Migration 0002's index matches the stream's ORDER BY. With sequential scans priced out, the planner reads the
    index; if the index could not give the order, a Sort node would appear on top of it."""
    insert(conn, [(GV, "marks", f"{n % 3}.csv", n, {"Code": str(n)}) for n in range(1, 50)])
    conn.execute("ANALYZE raw_records")

    with conn.transaction():
        conn.execute("SET LOCAL enable_seqscan = off")
        query = sql.SQL("EXPLAIN (FORMAT JSON) {}").format(stream_query(["Code", "Marks"]))
        row = conn.execute(query, stream_params(GV, "marks", ["Code", "Marks"])).fetchone()

    assert row is not None
    nodes = plan_nodes(row[0][0]["Plan"])
    assert [node.get("Index Name") for node in nodes if "Index Name" in node] == ["raw_records_stream_idx"]
    assert not [node for node in nodes if node["Node Type"] in ("Sort", "Incremental Sort")]


def test_the_dataset_lock_must_be_held_by_a_transaction(conn: psycopg.Connection) -> None:
    """In autocommit mode outside a transaction block the lock would last one statement, so it is refused."""
    with pytest.raises(RuntimeError, match="inside one"):
        datasets.lock(conn, 1)
    with conn.transaction():
        datasets.lock(conn, 1)
        held = conn.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted").fetchone()
        assert held == (1,)
