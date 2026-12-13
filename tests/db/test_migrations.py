"""The initial migration: up, down, up again; raw_records is the loader's table in either order (A25, A26)."""

from __future__ import annotations

import psycopg
import pytest

from app.db.migrations import current_revision, ensure_schema_current, head_revision
from scripts import testdb

OUR_TABLES = {
    "datasets",
    "suggestions",
    "check_failures",
    "check_failure_counts",
    "schema_versions",
    "jobs",
    "clean_tables",
    "active_versions",
    "activation_log",
}
TERM1_RAW_ROWS = 371_415  # docs/data-recon.md


def public_tables(conn: psycopg.Connection) -> set[str]:
    rows = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()
    return {row[0] for row in rows}


def schema_exists(conn: psycopg.Connection, name: str) -> bool:
    row = conn.execute("SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = %s)", (name,)).fetchone()
    return bool(row and row[0])


def function_exists(conn: psycopg.Connection, name: str) -> bool:
    row = conn.execute("SELECT EXISTS (SELECT 1 FROM pg_proc WHERE proname = %s)", (name,)).fetchone()
    return bool(row and row[0])


def raw_records_shape(conn: psycopg.Connection) -> tuple[list[tuple[str, ...]], list[str]]:
    """Columns (name, type, nullable, default) and index definitions of raw_records."""
    columns = conn.execute(
        """
        SELECT column_name, data_type, is_nullable, coalesce(column_default, '')
          FROM information_schema.columns
         WHERE table_schema = 'public' AND table_name = 'raw_records'
         ORDER BY ordinal_position
        """
    ).fetchall()
    indexes = conn.execute(
        "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' AND tablename = 'raw_records' ORDER BY indexname"
    ).fetchall()
    return [tuple(c) for c in columns], [i[0] for i in indexes]


def raw_count(conn: psycopg.Connection) -> int:
    row = conn.execute("SELECT count(*) FROM raw_records").fetchone()
    assert row is not None
    return int(row[0])


def test_upgrade_downgrade_upgrade(empty_db: str) -> None:
    with psycopg.connect(empty_db, autocommit=True) as conn:
        assert current_revision(conn) is None

        testdb.migrate(empty_db)
        assert public_tables(conn) >= OUR_TABLES | {"raw_records", "alembic_version"}
        assert schema_exists(conn, "clean")
        assert function_exists(conn, "make_date_or_null")
        assert current_revision(conn) == head_revision()

        testdb.downgrade(empty_db)
        assert public_tables(conn) == {"raw_records", "alembic_version"}  # raw_records stays (A25)
        assert not schema_exists(conn, "clean")
        assert not function_exists(conn, "make_date_or_null")
        assert not function_exists(conn, "forbid_schema_version_changes")
        assert current_revision(conn) is None

        testdb.migrate(empty_db)
        assert public_tables(conn) >= OUR_TABLES | {"raw_records"}
        assert current_revision(conn) == head_revision()


def test_downgrade_keeps_raw_records(migrated_db: str) -> None:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data) "
            "VALUES (%s, %s, %s, %s, %s::jsonb)",
            ("green_valley", "students", "a.csv", 1, '{"Name": "Asha"}'),
        )
        testdb.downgrade(migrated_db)
        assert raw_count(conn) == 1


STREAM_INDEX = (
    "CREATE INDEX raw_records_stream_idx ON public.raw_records USING btree "
    '(tenant_id, dataset, source_file COLLATE "C", source_row, id)'
)


def test_raw_records_is_exactly_the_loaders_table(empty_db: str) -> None:
    """Same columns, types, defaults and index, whether the loader or migration 0001 created it. Migration 0002 then
    adds exactly one index, and nothing else."""
    testdb.load_seed(empty_db)
    with psycopg.connect(empty_db, autocommit=True) as conn:
        made_by_loader = raw_records_shape(conn)

    testdb.reset(empty_db)
    testdb.migrate(empty_db, "0001")
    with psycopg.connect(empty_db, autocommit=True) as conn:
        assert raw_records_shape(conn) == made_by_loader
        assert any("raw_records_tenant_dataset_idx" in index for index in made_by_loader[1])

        testdb.migrate(empty_db)
        columns, indexes = raw_records_shape(conn)
    assert columns == made_by_loader[0]
    assert sorted(indexes) == sorted([*made_by_loader[1], STREAM_INDEX])


def test_migrate_then_load_seed(empty_db: str) -> None:
    testdb.migrate(empty_db)
    testdb.load_seed(empty_db)

    with psycopg.connect(empty_db, autocommit=True) as conn:
        assert raw_count(conn) == TERM1_RAW_ROWS
        assert public_tables(conn) >= OUR_TABLES
    ensure_schema_current(empty_db)


def test_load_seed_then_migrate(empty_db: str) -> None:
    testdb.load_seed(empty_db)
    testdb.migrate(empty_db)

    with psycopg.connect(empty_db, autocommit=True) as conn:
        assert raw_count(conn) == TERM1_RAW_ROWS
        assert public_tables(conn) >= OUR_TABLES
        indexes = raw_records_shape(conn)[1]
        assert sum("raw_records_tenant_dataset_idx" in index for index in indexes) == 1
    ensure_schema_current(empty_db)


def test_reset_refuses_a_database_that_is_not_a_test_database() -> None:
    with pytest.raises(testdb.NotATestDatabaseError, match="must contain 'test'"):
        testdb.require_test_database("postgresql://u:p@localhost:5432/schoolsync", None)
    with pytest.raises(testdb.NotATestDatabaseError, match="also DATABASE_URL"):
        testdb.require_test_database(
            "postgresql://u:p@localhost:5432/school_test", "postgresql://other:pw@localhost/school_test"
        )
