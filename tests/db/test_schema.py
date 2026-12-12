"""Guarantees the schema itself gives: versions never change, dates never raise, groups never mix."""

from __future__ import annotations

from datetime import date

import psycopg
import pytest
from psycopg import errors


def new_dataset(conn: psycopg.Connection, tenant: str = "green_valley", name: str = "students") -> int:
    row = conn.execute(
        "INSERT INTO datasets (tenant_id, name) VALUES (%s, %s) RETURNING dataset_id", (tenant, name)
    ).fetchone()
    assert row is not None
    return int(row[0])


def save_version(conn: psycopg.Connection, dataset_id: int, version: int, tenant: str = "green_valley") -> None:
    conn.execute(
        "INSERT INTO schema_versions (tenant_id, dataset_id, version, change_type, columns, design_hash) "
        "VALUES (%s, %s, %s, 'first_version', '[]'::jsonb, 'hash')",
        (tenant, dataset_id, version),
    )


def test_update_and_delete_are_refused(conn: psycopg.Connection) -> None:
    dataset_id = new_dataset(conn)
    save_version(conn, dataset_id, 1)

    with pytest.raises(errors.RestrictViolation, match="append-only: UPDATE"):
        conn.execute("UPDATE schema_versions SET design_hash = 'changed'")
    with pytest.raises(errors.RestrictViolation, match="append-only: DELETE"):
        conn.execute("DELETE FROM schema_versions")
    with pytest.raises(errors.RestrictViolation, match="append-only: TRUNCATE"):
        conn.execute("TRUNCATE schema_versions CASCADE")

    row = conn.execute("SELECT design_hash FROM schema_versions").fetchone()
    assert row == ("hash",)


def test_a_version_belongs_to_its_datasets_school_group(conn: psycopg.Connection) -> None:
    dataset_id = new_dataset(conn, tenant="green_valley")
    with pytest.raises(errors.ForeignKeyViolation):
        save_version(conn, dataset_id, 1, tenant="sunrise")


def test_a_build_must_count_every_row(conn: psycopg.Connection) -> None:
    """clean_tables refuses counts where received != loaded + rejected (brief rule 11)."""
    dataset_id = new_dataset(conn)
    save_version(conn, dataset_id, 1)
    job = conn.execute(
        "INSERT INTO jobs (tenant_id, dataset_id, version) VALUES ('green_valley', %s, 1) RETURNING job_id",
        (dataset_id,),
    ).fetchone()
    assert job is not None
    with pytest.raises(errors.CheckViolation, match="clean_tables_every_row_counted"):
        conn.execute(
            "INSERT INTO clean_tables (tenant_id, dataset_id, version, job_id, rows_received, rows_loaded,"
            " rows_rejected, raw_count, raw_max_id) VALUES ('green_valley', %s, 1, %s, 10, 8, 1, 10, 99)",
            (dataset_id, job[0]),
        )


@pytest.mark.parametrize(
    ("y", "m", "d", "expected"),
    [
        (2026, 7, 5, date(2026, 7, 5)),
        (2026, 2, 31, None),
        (2026, 4, 31, None),
        (2024, 2, 29, date(2024, 2, 29)),
        (2025, 2, 29, None),
        (1900, 2, 29, None),
        (2000, 2, 29, date(2000, 2, 29)),
        (0, 1, 1, None),
        (9999, 12, 31, date(9999, 12, 31)),
        (10000, 1, 1, None),
        (2026, 13, 1, None),
        (2026, 0, 1, None),
        (2026, 1, 0, None),
        (None, 1, 1, None),
        (2026, None, 1, None),
    ],
)
def test_make_date_or_null(
    shared_migrated_db: str, y: int | None, m: int | None, d: int | None, expected: date | None
) -> None:
    with psycopg.connect(shared_migrated_db, autocommit=True) as conn:
        row = conn.execute("SELECT make_date_or_null(%s::integer, %s::integer, %s::integer)", (y, m, d)).fetchone()
    assert row == (expected,)


def test_make_date_or_null_is_immutable(shared_migrated_db: str) -> None:
    """IMMUTABLE lets it run inside index expressions and lets the planner fold constants."""
    with psycopg.connect(shared_migrated_db, autocommit=True) as conn:
        row = conn.execute(
            "SELECT provolatile, proparallel FROM pg_proc WHERE proname = 'make_date_or_null'"
        ).fetchone()
    assert row == ("i", "s")
