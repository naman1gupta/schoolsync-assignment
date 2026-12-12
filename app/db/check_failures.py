"""Every failing value of every check, per check run (decision 15, A1). Every function takes the tenant and filters
on it.

Runs are append-only: a run's failures are written once, with COPY, in the transaction that keeps the run, and never
changed or deleted afterwards (migration 0003). A later run adds its own.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass

import psycopg
from psycopg import sql

from app.domain.checks import Failure
from app.domain.cursors import FailuresCursor


@dataclass(frozen=True)
class StoredFailure:
    check_index: int
    check: str
    column: str | None
    source_file: str
    source_row: int
    raw_id: int
    value: str | None


def copy_failures(
    conn: psycopg.Connection, tenant_id: str, suggestion_id: uuid.UUID, run: int, failures: Iterable[Failure]
) -> int:
    """Write a run's failures with COPY, the fastest way into PostgreSQL. Returns how many were written."""
    count = 0
    with (
        conn.cursor() as cursor,
        cursor.copy(
            "COPY check_failures (tenant_id, suggestion_id, run, check_index, check_name, column_name, source_file,"
            " source_row, raw_id, value) FROM STDIN"
        ) as copy,
    ):
        for failure in failures:
            ref = failure.ref
            copy.write_row(
                (
                    tenant_id,
                    suggestion_id,
                    run,
                    failure.check_index,
                    failure.check.value,
                    failure.column,
                    ref.source_file,
                    ref.source_row,
                    ref.raw_id,
                    failure.value,
                )
            )
            count += 1
    return count


def page(
    conn: psycopg.Connection,
    tenant_id: str,
    suggestion_id: uuid.UUID,
    run: int,
    *,
    check: str | None,
    column: str | None,
    after: FailuresCursor | None,
    limit: int,
) -> list[StoredFailure]:
    """Up to `limit` failures of one run, in the order of the primary key: check index, then source_file (C collation,
    the column's own), source_row, raw id. `after` is the last item of the previous page. The filters and the cursor
    are values; only fixed pieces of SQL are put together here."""
    conditions = [sql.SQL("tenant_id = %s AND suggestion_id = %s AND run = %s")]
    params: list[object] = [tenant_id, suggestion_id, run]
    if check is not None:
        conditions.append(sql.SQL("check_name = %s"))
        params.append(check)
    if column is not None:
        conditions.append(sql.SQL("column_name = %s"))
        params.append(column)
    if after is not None:
        conditions.append(sql.SQL("(check_index, source_file, source_row, raw_id) > (%s, %s, %s, %s)"))
        params += [after.check_index, after.source_file, after.source_row, after.raw_id]
    query = sql.SQL(
        """
        SELECT check_index, check_name, column_name, source_file, source_row, raw_id, value
          FROM check_failures
         WHERE {conditions}
         ORDER BY check_index, source_file, source_row, raw_id
         LIMIT %s
        """
    ).format(conditions=sql.SQL(" AND ").join(conditions))
    rows = conn.execute(query, [*params, limit]).fetchall()
    return [StoredFailure(*row) for row in rows]
