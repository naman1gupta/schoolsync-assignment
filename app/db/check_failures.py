"""The failing values of every check, per check run, and how many each check found and stored (A1). Every function
takes the tenant and filters on it.

Runs are append-only: a run's failures and counts are written once, in the transaction that keeps the run, and never
changed or deleted afterwards (migrations 0003 and 0007). A later run adds its own.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass

import psycopg
from psycopg import sql

from app.domain.checks import CheckResult, Failure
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


@dataclass(frozen=True)
class CheckCounts:
    check_index: int
    check: str
    column: str | None
    failed: int
    stored: int
    capped: bool


def save_counts(
    conn: psycopg.Connection, tenant_id: str, suggestion_id: uuid.UUID, run: int, results: Iterable[CheckResult]
) -> None:
    """For each check of the run that failed at least once: how many values failed, were stored, and whether the
    store limit cut them."""
    rows = [
        (tenant_id, suggestion_id, run, index, r.check.value, r.column, r.failed, r.stored, r.capped)
        for index, r in enumerate(results)
        if r.failed
    ]
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO check_failure_counts (tenant_id, suggestion_id, run, check_index, check_name, column_name,"
            " failed, stored, capped) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            rows,
        )


def counts(
    conn: psycopg.Connection,
    tenant_id: str,
    suggestion_id: uuid.UUID,
    run: int,
    *,
    check: str | None,
    column: str | None,
) -> list[CheckCounts]:
    """The run's counts, in check order, filtered as the failures are. The filters are values."""
    rows = conn.execute(
        """
        SELECT check_index, check_name, column_name, failed, stored, capped
          FROM check_failure_counts
         WHERE tenant_id = %s AND suggestion_id = %s AND run = %s
           AND (%s::text IS NULL OR check_name = %s::text)
           AND (%s::text IS NULL OR column_name = %s::text)
         ORDER BY check_index
        """,
        (tenant_id, suggestion_id, run, check, check, column, column),
    ).fetchall()
    return [CheckCounts(*row) for row in rows]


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
