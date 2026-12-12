"""Reading built versions: which versions are built, and pages of their clean rows and rejected values.

Every function takes the tenant and filters on it where a registry is read; a clean table's name comes from a
dataset_id that was itself looked up by tenant, so it can only be one of the caller's own tables. Pages are keyset
pages in the order of the tables' indexes (app/db/builds.py): (source_file "C", source_row, raw_id), plus the column
for rejected values.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

import psycopg
from psycopg import sql

from app.db.builds import live_tables
from app.domain.cursors import RejectedCursor, RowsCursor
from app.domain.design import Column
from app.domain.joins import JoinCounts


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


# -- join checks ----------------------------------------------------------------------------------------------------

EVIDENCE: Final = 10
"""How many example values a join check logs of each kind."""


@dataclass(frozen=True)
class JoinStats:
    """A join check's counts, and evidence for the log: right values that repeat and are matched (each one a double
    count), and left values that match nothing. The response carries the counts only."""

    counts: JoinCounts
    repeated_right_matched: list[str]
    unmatched_left: list[str]


_JOIN_COUNTS = sql.SQL(
    """
    WITH l AS MATERIALIZED (SELECT {left_column} AS v, count(*) AS n FROM {left_table} GROUP BY 1),
         r AS MATERIALIZED (SELECT {right_column} AS v, count(*) AS n FROM {right_table} GROUP BY 1),
         m AS MATERIALIZED (SELECT l.v, l.n AS left_n, r.n AS right_n FROM l JOIN r ON r.v = l.v)
    SELECT (SELECT coalesce(sum(n), 0) FROM l)::bigint,
           (SELECT coalesce(sum(n), 0) FROM r)::bigint,
           NOT EXISTS (SELECT FROM l WHERE v IS NOT NULL AND n > 1),
           NOT EXISTS (SELECT FROM r WHERE v IS NOT NULL AND n > 1),
           (SELECT coalesce(sum(n), 0) FROM l WHERE v IS NOT NULL)::bigint,
           (SELECT coalesce(sum(left_n), 0) FROM m)::bigint,
           EXISTS (SELECT FROM m WHERE right_n > 1),
           ARRAY(SELECT m.v::text FROM m WHERE right_n > 1 ORDER BY m.v LIMIT %(evidence)s),
           ARRAY(SELECT l.v::text FROM l
                  WHERE l.v IS NOT NULL AND NOT EXISTS (SELECT FROM r WHERE r.v = l.v)
                  ORDER BY l.v LIMIT %(evidence)s)
    """
)


def join_counts(
    conn: psycopg.Connection, left: sql.Composable, left_column: str, right: sql.Composable, right_column: str
) -> JoinStats:
    """Count a join check in ONE statement, from per-value counts: each side is grouped by its column's value (one
    row per distinct value, with how many rows hold it), and only the two aggregates are joined. The rows are never
    joined to each other, so a many-to-many pair costs no more than one-to-one: the work is one scan and one
    aggregate per side, linear in their rows.

    - left_rows / right_rows count every row, empty values (NULL) included.
    - A side is unique when no non-NULL value has more than one row.
    - matched sums the left rows of every value the right side also has; NULL = NULL is never true, so empty values
      never match. left_values sums the left rows with a non-NULL value.
    - double_counts: some matched value has more than one right row, so each left row holding it matches several.
      A repeated right value no left row matches makes the right side non-unique but double-counts nothing.

    Values compare as their clean types: integers as bigint ("007" was loaded as 7), text exactly (trimmed when
    loaded; case matters). Both tables are read in one statement, so they come from one snapshot. `left` and `right`
    may be the same table (a self-join). The evidence is ordered by the typed value (m.v, not the text it is shown
    as), so integers come 1, 2, 10."""
    query = _JOIN_COUNTS.format(
        left_table=left,
        left_column=sql.Identifier(left_column),
        right_table=right,
        right_column=sql.Identifier(right_column),
    )
    row = conn.execute(query, {"evidence": EVIDENCE}).fetchone()
    if row is None:
        raise RuntimeError("the join count returned no row")
    left_rows, right_rows, left_unique, right_unique, left_values, matched, double_counts, repeated, unmatched = row
    counts = JoinCounts(
        left_rows=left_rows,
        right_rows=right_rows,
        left_unique=left_unique,
        right_unique=right_unique,
        left_values=left_values,
        matched=matched,
        double_counts=double_counts,
    )
    return JoinStats(counts, list(repeated), list(unmatched))


def clean_table(dataset_id: int, version: int) -> sql.Composable:
    """The live clean table of a built version, as an identifier."""
    return live_tables(dataset_id, version).identifiers()[0]
