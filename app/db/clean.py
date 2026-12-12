"""Reading built versions: which versions are built, and pages of their clean rows and rejected values.

Every function takes the tenant and filters on it where a registry is read; a clean table's name comes from a
dataset_id that was itself looked up by tenant, so it can only be one of the caller's own tables. Pages are keyset
pages in the order of the tables' indexes (app/db/builds.py): (source_file "C", source_row, raw_id), plus the column
for rejected values.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import psycopg
from psycopg import sql

from app.db.builds import live_tables
from app.domain.cursors import RejectedCursor, RowsCursor
from app.domain.design import Column


def is_built(conn: psycopg.Connection, tenant_id: str, dataset_id: int, version: int) -> bool:
    row = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM clean_tables WHERE tenant_id = %s AND dataset_id = %s AND version = %s)",
        (tenant_id, dataset_id, version),
    ).fetchone()
    return bool(row and row[0])


def default_version(conn: psycopg.Connection, tenant_id: str, dataset_id: int) -> int | None:
    """The version GET /rows reads when the request names none: the active version (the bonus's pointer, Phase 8),
    otherwise the highest version with a completed build. None when nothing is built."""
    row = conn.execute(
        """
        SELECT coalesce(
            (SELECT version FROM active_versions WHERE tenant_id = %(tenant)s AND dataset_id = %(dataset)s),
            (SELECT max(version) FROM clean_tables WHERE tenant_id = %(tenant)s AND dataset_id = %(dataset)s))
        """,
        {"tenant": tenant_id, "dataset": dataset_id},
    ).fetchone()
    return None if row is None or row[0] is None else int(row[0])


@dataclass(frozen=True)
class RowJson:
    """One clean row: its key (for the next cursor) and its JSON, rendered by PostgreSQL."""

    raw_id: int
    source_file: str
    source_row: int
    json: str


def rows_page(
    conn: psycopg.Connection,
    dataset_id: int,
    version: int,
    columns: Sequence[Column],
    after: RowsCursor | None,
    limit: int,
) -> list[RowJson]:
    """Up to `limit` rows after the cursor. PostgreSQL writes each row's JSON (row_to_json over source_file,
    source_row and the meaning columns, in the design's order): numeric keeps every digit (a Python float would not),
    dates come out as YYYY-MM-DD, booleans as true/false, NULL as null. The keys are the clean table's own column
    names, so no client string is involved, and raw_id stays out of the JSON."""
    fields: list[sql.Composable] = [sql.SQL("t.source_file"), sql.SQL("t.source_row")]
    fields += [sql.SQL("t.{}").format(sql.Identifier(str(column.meaning))) for column in columns]
    params: list[object] = []
    where = sql.SQL("")
    if after is not None:
        where = sql.SQL("WHERE (t.source_file, t.source_row, t.raw_id) > (%s, %s, %s)")
        params += [after.source_file, after.source_row, after.raw_id]
    params.append(limit)
    query = sql.SQL(
        """
        SELECT t.raw_id, t.source_file, t.source_row, (SELECT row_to_json(r) FROM (SELECT {fields}) AS r)::text
          FROM {table} AS t {where}
         ORDER BY t.source_file, t.source_row, t.raw_id
         LIMIT %s
        """
    ).format(
        fields=sql.SQL(", ").join(fields),
        table=live_tables(dataset_id, version).identifiers()[0],
        where=where,
    )
    return [RowJson(*row) for row in conn.execute(query, params).fetchall()]


@dataclass(frozen=True)
class Rejected:
    raw_id: int
    source_file: str
    source_row: int
    column: str | None
    value: str | None
    reason: str


def rejected_page(
    conn: psycopg.Connection, dataset_id: int, version: int, after: RejectedCursor | None, limit: int
) -> list[Rejected]:
    """Up to `limit` rejected values after the cursor, ordered by source_file ("C"), source_row, raw_id, column.

    A duplicate_id item (column NULL) is the only item of its row, so a cursor on one continues from the next row:
    the comparison then leaves the column out, which also keeps a NULL out of the row comparison."""
    params: list[object] = []
    where = sql.SQL("")
    if after is not None and after.column is None:
        where = sql.SQL("WHERE (source_file, source_row, raw_id) > (%s, %s, %s)")
        params += [after.source_file, after.source_row, after.raw_id]
    elif after is not None:
        where = sql.SQL("WHERE (source_file, source_row, raw_id, column_name) > (%s, %s, %s, %s)")
        params += [after.source_file, after.source_row, after.raw_id, after.column]
    params.append(limit)
    query = sql.SQL(
        """
        SELECT raw_id, source_file, source_row, column_name, value, reason
          FROM {table} {where}
         ORDER BY source_file, source_row, raw_id, column_name
         LIMIT %s
        """
    ).format(table=live_tables(dataset_id, version).identifiers()[1], where=where)
    return [Rejected(*row) for row in conn.execute(query, params).fetchall()]
