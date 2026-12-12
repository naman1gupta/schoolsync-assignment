"""The bonus's SQL (decision 12): the active pointer, the activation stack, the view for SQL consumers, and the A2
comparisons between two builds.

- active_versions holds the version readers see by default; activation_log is a stack (activate pushes, rollback pops
  by setting rolled_back_at). Both change together, under the dataset lock, in app/services/activation.py.
- clean.d{dataset_id}_current is a view over the active version's clean table, for SQL consumers. Versions have
  different columns, so it is dropped and created again (never CREATE OR REPLACE, never DROP ... CASCADE) in the
  transaction that moves the pointer, and in a build swap that replaces the active version's table.
- Rows of two builds are matched on (source_file, source_row, n): n numbers the raw rows that share a (source_file,
  source_row) by raw id, over every row the build received (loaded or rejected), so repeats pair up one to one and a
  reload that renumbers raw ids still matches (A2).

Table and view names come only from integers through sql.Identifier; meanings (a fixed enum) are quoted the same way.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

import psycopg
from psycopg import sql

from app.db.builds import SCHEMA, Tables, live_tables
from app.domain.design import Column, Meaning

EVIDENCE: Final = 10
"""How many rows, or students, a refusal lists."""


def current_view(dataset_id: int) -> str:
    """clean.d{dataset_id}_current: the active version's rows, for SQL consumers."""
    return f"d{int(dataset_id)}_current"


# -- the pointer and the stack -----------------------------------------------------------------------------------


def active_version(conn: psycopg.Connection, tenant_id: str, dataset_id: int) -> int | None:
    row = conn.execute(
        "SELECT version FROM active_versions WHERE tenant_id = %s AND dataset_id = %s", (tenant_id, dataset_id)
    ).fetchone()
    return None if row is None else int(row[0])


@dataclass(frozen=True)
class Entry:
    """One activation on the stack."""

    id: int
    version: int


def stack(conn: psycopg.Connection, tenant_id: str, dataset_id: int, depth: int = 2) -> list[Entry]:
    """The top `depth` activations not rolled back, top first."""
    rows = conn.execute(
        """
        SELECT id, version FROM activation_log
         WHERE tenant_id = %s AND dataset_id = %s AND rolled_back_at IS NULL
         ORDER BY id DESC
         LIMIT %s
        """,
        (tenant_id, dataset_id, depth),
    ).fetchall()
    return [Entry(int(row[0]), int(row[1])) for row in rows]


def push(conn: psycopg.Connection, tenant_id: str, dataset_id: int, version: int, *, base: bool = False) -> None:
    """Make `version` active: the pointer moves and the stack grows. Under the dataset lock, with the view. `base`:
    the version readers saw by default, recorded by the first activation (A19), not activated by a request."""
    conn.execute(
        """
        INSERT INTO active_versions (tenant_id, dataset_id, version) VALUES (%s, %s, %s)
        ON CONFLICT (dataset_id) DO UPDATE SET version = EXCLUDED.version, activated_at = now()
        """,
        (tenant_id, dataset_id, version),
    )
    conn.execute(
        "INSERT INTO activation_log (tenant_id, dataset_id, version, base) VALUES (%s, %s, %s, %s)",
        (tenant_id, dataset_id, version, base),
    )


def pop(conn: psycopg.Connection, tenant_id: str, dataset_id: int, top: Entry, below: Entry) -> None:
    """Take `top` off the stack; `below` is active again. Under the dataset lock, with the view."""
    conn.execute(
        "UPDATE activation_log SET rolled_back_at = now() WHERE tenant_id = %s AND dataset_id = %s AND id = %s",
        (tenant_id, dataset_id, top.id),
    )
    conn.execute(
        "UPDATE active_versions SET version = %s, activated_at = now() WHERE tenant_id = %s AND dataset_id = %s",
        (below.version, tenant_id, dataset_id),
    )


# -- the view ----------------------------------------------------------------------------------------------------


def drop_view(conn: psycopg.Connection, dataset_id: int) -> None:
    """Drop clean.d{id}_current. Plain DROP VIEW: nothing may depend on it, and a CASCADE would hide that."""
    conn.execute(sql.SQL("DROP VIEW IF EXISTS {}").format(sql.Identifier(SCHEMA, current_view(dataset_id))))


def create_view(conn: psycopg.Connection, dataset_id: int, version: int, columns: Sequence[Column]) -> None:
    """clean.d{id}_current over version `version`'s clean table: source_file, source_row, then one column per design
    column, named by meaning, in the design's order (the shape of a /rows row)."""
    rows, _ = live_tables(dataset_id, version).identifiers()
    names = [sql.Identifier("source_file"), sql.Identifier("source_row")]
    names += [sql.Identifier(column.meaning.value) for column in columns]
    conn.execute(
        sql.SQL("CREATE VIEW {view} AS SELECT {names} FROM {rows}").format(
            view=sql.Identifier(SCHEMA, current_view(dataset_id)), names=sql.SQL(", ").join(names), rows=rows
        )
    )


def replace_view(conn: psycopg.Connection, dataset_id: int, version: int, columns: Sequence[Column]) -> None:
    drop_view(conn, dataset_id)
    create_view(conn, dataset_id, version, columns)


# -- builds and their freshness ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class BuildRecord:
    """A completed build of a version: the job that made it (a rebuild changes it) and the raw rows it read."""

    version: int
    job_id: uuid.UUID
    raw_count: int
    raw_max_id: int | None


def build_of(conn: psycopg.Connection, tenant_id: str, dataset_id: int, version: int) -> BuildRecord | None:
    row = conn.execute(
        """
        SELECT version, job_id, raw_count, raw_max_id FROM clean_tables
         WHERE tenant_id = %s AND dataset_id = %s AND version = %s
        """,
        (tenant_id, dataset_id, version),
    ).fetchone()
    if row is None:
        return None
    return BuildRecord(int(row[0]), row[1], int(row[2]), None if row[3] is None else int(row[3]))


def raw_fingerprint(conn: psycopg.Connection, tenant_id: str, dataset: str) -> tuple[int, int | None]:
    """(count, max id) of the dataset's raw rows now: what a fresh build must have read (A18)."""
    row = conn.execute(
        "SELECT count(*), max(id) FROM raw_records WHERE tenant_id = %s AND dataset = %s", (tenant_id, dataset)
    ).fetchone()
    if row is None:  # an aggregate always returns a row
        raise RuntimeError("count(*) returned no row")
    return int(row[0]), None if row[1] is None else int(row[1])


# -- the A2 comparisons ------------------------------------------------------------------------------------------

_RECEIVED: Final = sql.SQL(
    """
    SELECT raw_id, source_file, source_row, loaded,
           row_number() OVER (PARTITION BY source_file, source_row ORDER BY raw_id) AS n
      FROM (SELECT raw_id, source_file, source_row, true AS loaded FROM {rows}
            UNION ALL
            SELECT DISTINCT raw_id, source_file, source_row, false FROM {rejected}) AS received
    """
)

_PAIRS: Final = sql.SQL(
    """
    CREATE TEMPORARY TABLE activation_pairs ON COMMIT DROP AS
    WITH active AS ({active}), candidate AS ({candidate})
    SELECT a.raw_id AS active_id, c.raw_id AS candidate_id, c.loaded AS candidate_loaded
      FROM active a
      JOIN candidate c ON c.source_file = a.source_file AND c.source_row = a.source_row AND c.n = a.n
     WHERE a.loaded
    """
)


def pair_rows(conn: psycopg.Connection, active: Tables, candidate: Tables) -> None:
    """Inside a transaction: the temp table activation_pairs, one row per row the active build loads that the
    candidate build also received (loaded or rejected). Rows only one build received are absent, not compared."""
    active_rows, active_rejected = active.identifiers()
    candidate_rows, candidate_rejected = candidate.identifiers()
    conn.execute(
        _PAIRS.format(
            active=_RECEIVED.format(rows=active_rows, rejected=active_rejected),
            candidate=_RECEIVED.format(rows=candidate_rows, rejected=candidate_rejected),
        )
    )


@dataclass(frozen=True)
class LostRow:
    source_file: str
    source_row: int
    column: str | None
    reason: str


def lost_rows(conn: psycopg.Connection, candidate: Tables) -> tuple[int, list[LostRow]]:
    """A2 rule 1: how many rows the active build loads that the candidate rejects, and the first values that sink them
    (one item per rejected value, in row order; column null for duplicate_id)."""
    _, rejected = candidate.identifiers()
    counted = conn.execute("SELECT count(*) FROM activation_pairs WHERE NOT candidate_loaded").fetchone()
    count = int(counted[0]) if counted else 0
    if count == 0:
        return 0, []
    rows = conn.execute(
        sql.SQL(
            """
            SELECT r.source_file, r.source_row, r.column_name, r.reason
              FROM activation_pairs p JOIN {rejected} r ON r.raw_id = p.candidate_id
             WHERE NOT p.candidate_loaded
             ORDER BY r.source_file, r.source_row, r.raw_id, r.column_name NULLS FIRST
             LIMIT %s
            """
        ).format(rejected=rejected),
        (EVIDENCE,),
    ).fetchall()
    return count, [LostRow(str(row[0]), int(row[1]), row[2], str(row[3])) for row in rows]


@dataclass(frozen=True)
class StudentTotal:
    student_id: str | None
    active_total: str | None
    new_total: str | None


@dataclass(frozen=True)
class Totals:
    """One integer or decimal meaning both versions have, over the rows both load. Sums are exact decimal strings."""

    meaning: Meaning
    rows: int
    active_sum: str | None
    new_sum: str | None
    sum_changed: bool
    students_changed: int
    students: list[StudentTotal]

    @property
    def changed(self) -> bool:
        return self.sum_changed or self.students_changed > 0


_LOADED_BY_BOTH: Final = sql.SQL(
    """
    FROM activation_pairs p
    JOIN {active} a ON a.raw_id = p.active_id
    JOIN {candidate} c ON c.raw_id = p.candidate_id
   WHERE p.candidate_loaded
    """
)


def totals(conn: psycopg.Connection, active: Tables, candidate: Tables, meaning: Meaning, by_student: bool) -> Totals:
    """A2 rules 2 and 3 for one meaning: its sum over the rows both versions load, and, when both versions have a
    student_id, every student's total (each version grouping by its own student_id, as text)."""
    active_rows, _ = active.identifiers()
    candidate_rows, _ = candidate.identifiers()
    column = sql.Identifier(meaning.value)
    loaded_by_both = _LOADED_BY_BOTH.format(active=active_rows, candidate=candidate_rows)
    summed = conn.execute(
        sql.SQL(
            "SELECT count(*), trim_scale(sum(a.{m}))::text, trim_scale(sum(c.{m}))::text,"
            " sum(a.{m}) IS DISTINCT FROM sum(c.{m}) {both}"
        ).format(m=column, both=loaded_by_both)
    ).fetchone()
    if summed is None:  # an aggregate always returns a row
        raise RuntimeError("sum() returned no row")
    students: list[StudentTotal] = []
    students_changed = 0
    if by_student:
        student = sql.Identifier(Meaning.STUDENT_ID.value)
        rows = conn.execute(
            sql.SQL(
                """
                WITH active AS (SELECT a.{s}::text AS student, sum(a.{m}) AS total {both} GROUP BY 1),
                     candidate AS (SELECT c.{s}::text AS student, sum(c.{m}) AS total {both} GROUP BY 1)
                SELECT coalesce(a.student, c.student), trim_scale(a.total)::text, trim_scale(c.total)::text,
                       count(*) OVER ()
                  FROM active a
                  FULL JOIN candidate c
                    ON (a.student IS NULL) = (c.student IS NULL) AND coalesce(a.student, '') = coalesce(c.student, '')
                 WHERE a.total IS DISTINCT FROM c.total
                 ORDER BY coalesce(a.student, c.student) COLLATE "C" NULLS FIRST
                 LIMIT %s
                """
            ).format(s=student, m=column, both=loaded_by_both),
            (EVIDENCE,),
        ).fetchall()
        students = [StudentTotal(row[0], row[1], row[2]) for row in rows]
        students_changed = int(rows[0][3]) if rows else 0
    return Totals(meaning, int(summed[0]), summed[1], summed[2], bool(summed[3]), students_changed, students)
