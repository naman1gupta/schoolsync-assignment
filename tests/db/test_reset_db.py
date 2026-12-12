"""make reset-db (scripts/reset_db.py): everything the service owns goes, the raw rows stay."""

from __future__ import annotations

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from scripts.reset_db import reset

SERVICE_TABLES = (
    "datasets",
    "suggestions",
    "schema_versions",
    "check_failures",
    "check_failure_counts",
    "jobs",
    "clean_tables",
)


def test_reset_keeps_raw_rows_and_wipes_the_rest(migrated_db: str) -> None:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)"
            " VALUES ('green_valley', 'marks', 'm.csv', 1, %s), ('sunrise', 'marks', 'm.csv', 1, %s)",
            (Jsonb({"Code": "S1"}), Jsonb({"Code": "S2"})),
        )
        conn.execute("INSERT INTO datasets (tenant_id, name) VALUES ('green_valley', 'marks')")
        conn.execute("CREATE TABLE clean.d1_v1 (raw_id bigint)")

    assert reset(migrated_db) == (2, 2)

    with psycopg.connect(migrated_db) as conn:
        assert conn.execute("SELECT count(*) FROM raw_records").fetchone() == (2,)
        for table in SERVICE_TABLES:
            count = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
            assert conn.execute(count).fetchone() == (0,), table
        assert conn.execute("SELECT to_regclass('clean.d1_v1')").fetchone() == (None,)
