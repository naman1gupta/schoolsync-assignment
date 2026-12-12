"""Reading raw_records, the loader's table. Every function takes the tenant and filters on it.

The dataset name and the source column names are the client's strings: they are only ever passed as query parameters,
never used as identifiers.
"""

from __future__ import annotations

import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Final

import psycopg
from psycopg import sql

from app.domain.checks import RawRow, RowRef

STREAM_BATCH: Final = 5_000
"""Rows per round trip of the server-side cursor. Measured on GV attendance (250k rows): 100 rows per fetch takes 2.5x
as long as 5,000; above 5,000 nothing improves. 5,000 rows of a few short values is well under a megabyte."""

# The ORDER BY the checks need (decision 4). migrations/versions/0002 indexes exactly this, so there is no sort.
_STREAM = sql.SQL(
    """
    SELECT id, source_file, source_row{values}
      FROM raw_records
     WHERE tenant_id = %s AND dataset = %s
     ORDER BY source_file COLLATE "C", source_row, id
    """
)
# Per source column: is the key present (`?`), and its text (`->>`, NULL for a JSON null) (decision 5). Only these
# keys leave the database, never the whole row_data document.
_KEY = sql.SQL(", row_data ? %s, row_data ->> %s")


def dataset_has_raw_rows(conn: psycopg.Connection, tenant_id: str, dataset: str) -> bool:
    """openapi.yaml: a dataset exists for a tenant when it has at least one row in raw_records."""
    row = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM raw_records WHERE tenant_id = %s AND dataset = %s)",
        (tenant_id, dataset),
    ).fetchone()
    return bool(row and row[0])


@dataclass
class StreamStats:
    """What a stream cost: rows read, and seconds spent waiting for the database (query and fetches)."""

    rows: int = 0
    fetch_s: float = 0.0


def stream_query(source_names: Sequence[str]) -> sql.Composed:
    """The stream's SQL for these source columns: their names become %s parameters, never SQL text."""
    return _STREAM.format(values=sql.Composed([_KEY] * len(source_names)))


def stream_params(tenant_id: str, dataset: str, source_names: Sequence[str]) -> list[str]:
    keys = [name for source_name in source_names for name in (source_name, source_name)]
    return [*keys, tenant_id, dataset]


def stream_rows(
    conn: psycopg.Connection,
    tenant_id: str,
    dataset: str,
    source_names: Sequence[str],
    stats: StreamStats | None = None,
    batch: int = STREAM_BATCH,
) -> Iterator[RawRow]:
    """The dataset's raw rows, in check order, each with the values of `source_names` that are present.

    One SELECT through a server-side cursor, fetched `batch` rows at a time, so memory holds one batch however big the
    dataset is. The cursor lives in a transaction: call it inside one, and read the iterator to the end (or close it)
    before that transaction ends.
    """
    stats = stats if stats is not None else StreamStats()
    names = tuple(source_names)
    with conn.cursor(name="raw_stream") as cursor:
        started = time.perf_counter()
        cursor.execute(stream_query(names), stream_params(tenant_id, dataset, names))
        while True:
            rows = cursor.fetchmany(batch)
            stats.fetch_s += time.perf_counter() - started
            if not rows:
                return
            stats.rows += len(rows)
            for row in rows:
                # row = (id, source_file, source_row, present_1, text_1, present_2, text_2, ...)
                values = {name: row[4 + 2 * i] for i, name in enumerate(names) if row[3 + 2 * i]}
                yield RawRow(RowRef(row[1], row[2], row[0]), values)
            started = time.perf_counter()
