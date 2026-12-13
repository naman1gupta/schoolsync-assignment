"""The SQL of a build, step by step (ADR 0001: decision 3, builds are set-based; decision 2, tables named from
surrogate ids).

app/services/builds.py runs these steps in order, in one transaction, then swaps the result in with swap() in a second,
short one. Every table name comes from integers (dataset_id, version, the job's seq and attempt) and goes into the SQL
through sql.Identifier; every client string (the dataset name, the source column names, empty_values) is a parameter.
Columns of a clean table are named by meaning, a fixed enum, and quoted all the same.

The steps:
- read_rows: the dataset's raw rows, read once, cast per column (app/db/sqlcast.py) into the temp table build_rows.
- find_rejections: into the temp table build_rejected. Every bad value (cannot_convert; empty_not_allowed for a column
  that can't be empty or is part of the ID), unpivoted one item per value with a LATERAL VALUES list. Then, among the
  rows with no bad value, each row whose typed ID values repeat an earlier row's (by source_file in "C" order,
  source_row, raw id) gets one duplicate_id item with column and value NULL.
- load: every row not rejected into the staging table, in reading order; every rejected item into its _rej table.
- index and analyze: the indexes are built after loading (faster than maintaining them row by row), then statistics.
- rejected_rows: how many distinct rows were rejected, to check that received = loaded + rejected.
- swap: drop the live tables, rename staging to live, record the build in clean_tables.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

import psycopg
from psycopg import sql

from app.db.sqlcast import SQL_TYPES, Params, cast_query
from app.domain.casting import ColumnType
from app.domain.design import Column

SCHEMA: Final = "clean"
ROW_KEY: Final = ("raw_id", "source_file", "source_row")
"""The first three columns of every clean table. No meaning has one of these names (checked in _check_columns)."""

_STAGING_NAME: Final = re.compile(r"d([0-9]+)_v([0-9]+)_b([0-9]+)_([0-9]+)(_rej)?")


@dataclass(frozen=True)
class Tables:
    """A clean table and its rejected-values table, by name inside schema clean."""

    rows: str
    rejected: str

    def identifiers(self) -> tuple[sql.Identifier, sql.Identifier]:
        return sql.Identifier(SCHEMA, self.rows), sql.Identifier(SCHEMA, self.rejected)


def live_tables(dataset_id: int, version: int) -> Tables:
    """clean.d{dataset_id}_v{version} and its _rej: what readers read."""
    name = f"d{int(dataset_id)}_v{int(version)}"
    return Tables(name, f"{name}_rej")


def staging_tables(dataset_id: int, version: int, seq: int, attempt: int) -> Tables:
    """clean.d{dataset_id}_v{version}_b{seq}_{attempt} and its _rej: one build attempt's work, until the swap."""
    name = f"d{int(dataset_id)}_v{int(version)}_b{int(seq)}_{int(attempt)}"
    return Tables(name, f"{name}_rej")


def _check_columns(columns: Sequence[Column]) -> None:
    meanings = [str(column.meaning) for column in columns]
    if len(set(meanings)) != len(meanings) or set(meanings) & set(ROW_KEY):
        raise ValueError("a design's meanings must be distinct and never name a row-key column")


def _bad(columns: Sequence[Column]) -> sql.Composable:
    """True for a row with at least one bad value: a failed cast, or an empty column that must have a value."""
    parts: list[sql.Composable] = []
    for i, column in enumerate(columns):
        parts.append(sql.SQL("b.{}").format(sql.Identifier(f"failed_{i}")))
        if not column.can_be_empty or column.part_of_id:
            parts.append(sql.SQL("b.{}").format(sql.Identifier(f"empty_{i}")))
    return sql.SQL(" OR ").join(parts) if parts else sql.SQL("FALSE")


# -- the steps --------------------------------------------------------------------------------------------------


def read_rows(
    conn: psycopg.Connection, tenant_id: str, dataset: str, columns: Sequence[Column]
) -> tuple[int, int | None]:
    """Read the dataset's raw rows once, cast, into build_rows. Returns (rows read, highest raw id): the raw
    fingerprint of exactly what this build read."""
    _check_columns(columns)
    definitions: list[sql.Composable] = [
        sql.SQL("raw_id bigint NOT NULL, source_file text NOT NULL, source_row integer")
    ]
    for i, column in enumerate(columns):
        definitions.append(
            sql.SQL("{raw} text, {empty} boolean NOT NULL, {value} {type}, {failed} boolean NOT NULL").format(
                raw=sql.Identifier(f"raw_{i}"),
                empty=sql.Identifier(f"empty_{i}"),
                value=sql.Identifier(f"value_{i}"),
                type=SQL_TYPES[column.type],
                failed=sql.Identifier(f"failed_{i}"),
            )
        )
    create = sql.SQL("CREATE TEMP TABLE build_rows ({definitions}) ON COMMIT DROP").format(
        definitions=sql.SQL(", ").join(definitions)
    )
    conn.execute(create)

    params = Params()
    raws = [sql.SQL("r.row_data ->> {key}").format(key=params.add("key", column.source_name)) for column in columns]
    query = cast_query(
        columns,
        raws,
        source=sql.SQL("raw_records AS r"),
        keep=sql.SQL("r.id, r.source_file, r.source_row"),
        where=sql.SQL("r.tenant_id = {tenant} AND r.dataset = {dataset}").format(
            tenant=params.add("tenant", tenant_id), dataset=params.add("dataset", dataset)
        ),
        params=params,
    )
    insert = sql.SQL("INSERT INTO build_rows {query}").format(query=query)
    # Memoize over the LATERAL stages never hits (every row's values differ) and costs ~15% here (app/db/sqlcast.py).
    conn.execute("SELECT set_config('enable_memoize', 'off', true)")
    conn.execute(insert, params)
    row = conn.execute("SELECT count(*), max(raw_id) FROM build_rows").fetchone()
    if row is None:
        raise RuntimeError("count(*) returned no row")
    return int(row[0]), None if row[1] is None else int(row[1])


def find_rejections(conn: psycopg.Connection, columns: Sequence[Column]) -> None:
    """Fill build_rejected: every bad value, then one duplicate_id item per row repeating an earlier row's typed ID."""
    conn.execute(
        """
        CREATE TEMP TABLE build_rejected (
            raw_id bigint NOT NULL, source_file text NOT NULL, source_row integer NOT NULL,
            column_name text, value text, reason text NOT NULL
        ) ON COMMIT DROP
        """
    )
    if not columns:
        return
    params = Params()
    items: list[sql.Composable] = []
    for i, column in enumerate(columns):
        must_have_value = not column.can_be_empty or column.part_of_id
        reason = (
            sql.SQL("CASE WHEN b.{failed} THEN 'cannot_convert' WHEN b.{empty} THEN 'empty_not_allowed' END")
            if must_have_value
            else sql.SQL("CASE WHEN b.{failed} THEN 'cannot_convert' END")
        ).format(failed=sql.Identifier(f"failed_{i}"), empty=sql.Identifier(f"empty_{i}"))
        items.append(
            sql.SQL("({name}::text, b.{raw}, {reason})").format(
                name=params.add("column", column.source_name), raw=sql.Identifier(f"raw_{i}"), reason=reason
            )
        )
    bad_values = sql.SQL(
        """
        INSERT INTO build_rejected (raw_id, source_file, source_row, column_name, value, reason)
        SELECT b.raw_id, b.source_file, b.source_row, v.column_name, v.value, v.reason
          FROM build_rows AS b
         CROSS JOIN LATERAL (VALUES {items}) AS v (column_name, value, reason)
         WHERE ({bad}) AND v.reason IS NOT NULL
        """
    ).format(items=sql.SQL(", ").join(items), bad=_bad(columns))
    conn.execute(bad_values, params)

    # Partitioning needs only equality. For text, equality under the database's (deterministic) collation is byte
    # equality, so COLLATE "C" gives the same groups and sorts several times faster than en_US.
    id_values = [
        (sql.SQL('b.{} COLLATE "C"') if c.type is ColumnType.TEXT else sql.SQL("b.{}")).format(
            sql.Identifier(f"value_{i}")
        )
        for i, c in enumerate(columns)
        if c.part_of_id
    ]
    if not id_values:
        return
    duplicates = sql.SQL(
        """
        INSERT INTO build_rejected (raw_id, source_file, source_row, column_name, value, reason)
        SELECT d.raw_id, d.source_file, d.source_row, NULL, NULL, 'duplicate_id'
          FROM (SELECT b.raw_id, b.source_file, b.source_row,
                       row_number() OVER (PARTITION BY {id_values}
                                          ORDER BY b.source_file COLLATE "C", b.source_row, b.raw_id) AS rn
                  FROM build_rows AS b
                 WHERE NOT ({bad})) AS d
         WHERE d.rn > 1
        """
    ).format(id_values=sql.SQL(", ").join(id_values), bad=_bad(columns))
    conn.execute(duplicates)


def load(conn: psycopg.Connection, columns: Sequence[Column], staging: Tables) -> int:
    """Create the staging tables and fill them in reading order. Returns the rows loaded."""
    rows, rejected = staging.identifiers()
    definitions: list[sql.Composable] = [
        sql.SQL('raw_id bigint NOT NULL, source_file text COLLATE "C" NOT NULL, source_row integer NOT NULL')
    ]
    definitions += [
        sql.SQL("{name} {type}").format(name=sql.Identifier(str(column.meaning)), type=SQL_TYPES[column.type])
        for column in columns
    ]
    create_rows = sql.SQL("CREATE TABLE {rows} ({definitions})").format(
        rows=rows, definitions=sql.SQL(", ").join(definitions)
    )
    conn.execute(create_rows)
    create_rejected = sql.SQL(
        """
        CREATE TABLE {rejected} (
            raw_id bigint NOT NULL, source_file text COLLATE "C" NOT NULL, source_row integer NOT NULL,
            column_name text COLLATE "C", value text, reason text NOT NULL
        )
        """
    ).format(rejected=rejected)
    conn.execute(create_rejected)

    values = [sql.SQL("b.{}").format(sql.Identifier(f"value_{i}")) for i in range(len(columns))]
    insert_rows = sql.SQL(
        """
        INSERT INTO {rows}
        SELECT b.raw_id, b.source_file, b.source_row{values}
          FROM build_rows AS b
         WHERE NOT EXISTS (SELECT 1 FROM build_rejected AS x WHERE x.raw_id = b.raw_id)
         ORDER BY b.source_file COLLATE "C", b.source_row, b.raw_id
        """
    ).format(rows=rows, values=sql.Composed([sql.SQL(", {}").format(v) for v in values]))
    loaded = conn.execute(insert_rows).rowcount
    insert_rejected = sql.SQL(
        """
        INSERT INTO {rejected}
        SELECT raw_id, source_file, source_row, column_name, value, reason
          FROM build_rejected
         ORDER BY source_file COLLATE "C", source_row, raw_id, column_name COLLATE "C"
        """
    ).format(rejected=rejected)
    conn.execute(insert_rejected)
    return loaded


def index(conn: psycopg.Connection, staging: Tables) -> None:
    """The keys readers page by: (source_file "C", source_row, raw_id) for rows, plus the column for rejected
    values. raw_id is the primary key: one clean row per raw row."""
    rows, rejected = staging.identifiers()
    statements = [
        sql.SQL("ALTER TABLE {rows} ADD CONSTRAINT {pkey} PRIMARY KEY (raw_id)").format(
            rows=rows, pkey=sql.Identifier(f"{staging.rows}_pkey")
        ),
        sql.SQL("CREATE UNIQUE INDEX {name} ON {rows} (source_file, source_row, raw_id)").format(
            name=sql.Identifier(f"{staging.rows}_order_idx"), rows=rows
        ),
        sql.SQL("CREATE INDEX {name} ON {rejected} (source_file, source_row, raw_id, column_name)").format(
            name=sql.Identifier(f"{staging.rejected}_order_idx"), rejected=rejected
        ),
    ]
    for statement in statements:
        conn.execute(statement)


def analyze(conn: psycopg.Connection, staging: Tables) -> None:
    rows, rejected = staging.identifiers()
    conn.execute(sql.SQL("ANALYZE {rows}, {rejected}").format(rows=rows, rejected=rejected))


def rejected_rows(conn: psycopg.Connection) -> int:
    row = conn.execute("SELECT count(DISTINCT raw_id) FROM build_rejected").fetchone()
    return 0 if row is None else int(row[0])


# -- the swap ---------------------------------------------------------------------------------------------------


def live_build(conn: psycopg.Connection, tenant_id: str, dataset_id: int, version: int) -> tuple[int, uuid.UUID] | None:
    """The seq and job_id of the job whose build of this version is live, or None if the version was never built."""
    row = conn.execute(
        """
        SELECT j.seq, j.job_id FROM clean_tables c JOIN jobs j ON j.job_id = c.job_id
         WHERE c.tenant_id = %s AND c.dataset_id = %s AND c.version = %s
        """,
        (tenant_id, dataset_id, version),
    ).fetchone()
    return None if row is None else (int(row[0]), row[1])


@dataclass(frozen=True)
class Built:
    """What the swap records in clean_tables."""

    tenant_id: str
    dataset_id: int
    version: int
    job_id: object
    received: int
    loaded: int
    rejected: int
    raw_count: int
    raw_max_id: int | None


def swap(conn: psycopg.Connection, staging: Tables, built: Built) -> None:
    """Inside the swap's transaction, under the dataset lock: the staging tables become the live ones, and
    clean_tables says so. Catalog changes only, so it takes milliseconds once it has its locks."""
    live = live_tables(built.dataset_id, built.version)
    live_rows, live_rejected = live.identifiers()
    staging_rows, staging_rejected = staging.identifiers()
    statements = [
        sql.SQL("DROP TABLE IF EXISTS {rows}, {rejected}").format(rows=live_rows, rejected=live_rejected),
        sql.SQL("ALTER TABLE {old} RENAME TO {new}").format(old=staging_rows, new=sql.Identifier(live.rows)),
        sql.SQL("ALTER TABLE {old} RENAME TO {new}").format(old=staging_rejected, new=sql.Identifier(live.rejected)),
    ]
    for old, new in (
        (f"{staging.rows}_pkey", f"{live.rows}_pkey"),
        (f"{staging.rows}_order_idx", f"{live.rows}_order_idx"),
        (f"{staging.rejected}_order_idx", f"{live.rejected}_order_idx"),
    ):
        statements.append(
            sql.SQL("ALTER INDEX {old} RENAME TO {new}").format(
                old=sql.Identifier(SCHEMA, old), new=sql.Identifier(new)
            )
        )
    for statement in statements:
        conn.execute(statement)
    conn.execute(
        """
        INSERT INTO clean_tables (tenant_id, dataset_id, version, job_id, rows_received, rows_loaded, rows_rejected,
                                  raw_count, raw_max_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (dataset_id, version) DO UPDATE
           SET job_id = EXCLUDED.job_id, rows_received = EXCLUDED.rows_received,
               rows_loaded = EXCLUDED.rows_loaded, rows_rejected = EXCLUDED.rows_rejected,
               raw_count = EXCLUDED.raw_count, raw_max_id = EXCLUDED.raw_max_id, built_at = now()
        """,
        (
            built.tenant_id,
            built.dataset_id,
            built.version,
            built.job_id,
            built.received,
            built.loaded,
            built.rejected,
            built.raw_count,
            built.raw_max_id,
        ),
    )


# -- cleaning up ------------------------------------------------------------------------------------------------


def drop(conn: psycopg.Connection, tables: Tables) -> None:
    rows, rejected = tables.identifiers()
    conn.execute(sql.SQL("DROP TABLE IF EXISTS {rows}, {rejected}").format(rows=rows, rejected=rejected))


def staging_tables_in(conn: psycopg.Connection) -> list[tuple[str, int, int]]:
    """(name, seq, attempt) of every staging table in schema clean, as the catalog lists them now."""
    rows = conn.execute(
        """
        SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = %s AND c.relkind = 'r'
        """,
        (SCHEMA,),
    ).fetchall()
    found = []
    for (name,) in rows:
        match = _STAGING_NAME.fullmatch(name)
        if match:
            found.append((str(name), int(match.group(3)), int(match.group(4))))
    return found


def drop_table(conn: psycopg.Connection, name: str) -> None:
    """Drop one table of schema clean by its catalog name (always through sql.Identifier)."""
    conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(SCHEMA, name)))
