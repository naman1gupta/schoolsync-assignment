"""On the real term 1 seed, a build rejects exactly what the checks counted.

The checks cast in Python and the build in SQL; this is tests/db/test_sqlcast.py's parity again, on the 374,481 real
rows. Compared, per design:
- per column, `cannot_convert` items == type_cast's failed;
- per column that can't be empty, `empty_not_allowed` items == not_empty's failed;
- rows with an empty ID value == id_not_empty's failed.

Two sets of designs:
- every term 1 seed suggestion as the AI wrote it. Several can't be approved (their data checks fail), so the build's
  steps run directly on their design, in a transaction that is rolled back. These carry the interesting numbers (GV
  marks with "AB", Sunrise classes' Std as an integer, Sunrise's empty scores).
- the same designs approved with the public kit's TERM1_FIXES (read from tests/public/conftest.py, not copied) and
  built for real through the job runner.
"""

from __future__ import annotations

import json
from collections import Counter

import psycopg
import pytest

from app.api.schemas import CheckResultOut
from app.db import builds as build_sql
from app.domain.design import parse_suggestion
from app.services import suggestions
from app.services.versions import get_version
from tests.db.building import Service
from tests.db.seed import SEED_DESIGNS, approve_with_fixes, seed_design

Counts = dict[tuple[str, str | None], int]
Rejected = tuple[str, int, str | None, str]


def expected_from(checks: list[CheckResultOut]) -> Counts:
    """What the checks counted, named the way the build's rejections are."""
    expected: Counts = {}
    for check in checks:
        if check.check == "type_cast":
            expected[("cannot_convert", check.column)] = check.failed
        elif check.check == "not_empty":
            expected[("empty_not_allowed", check.column)] = check.failed
        elif check.check == "id_not_empty":
            expected[("rows with an empty ID", None)] = check.failed
    return expected


def counted(rejected: list[Rejected], id_columns: set[str], expected: Counts) -> Counts:
    """The same numbers, counted from the build's rejected values (source_file, source_row, column, reason)."""
    by_column = Counter((reason, column) for _file, _row, column, reason in rejected)
    empty_id_rows = {
        (source_file, source_row)
        for source_file, source_row, column, reason in rejected
        if reason == "empty_not_allowed" and column in id_columns
    }
    return {key: len(empty_id_rows) if key[0] == "rows with an empty ID" else by_column[key] for key in expected}


@pytest.mark.parametrize("stem", SEED_DESIGNS)
def test_the_build_sql_rejects_what_the_suggestion_as_written_counted(seeded: Service, stem: str) -> None:
    tenant, body = seed_design(stem)
    result = suggestions.create(seeded.pool, tenant, json.dumps(body).encode())
    missing = {check.column for check in result.checks if check.check == "column_exists" and not check.passed}
    columns = [c for c in parse_suggestion(body, tenant).columns if c.source_name not in missing]

    with psycopg.connect(seeded.url) as conn:
        build_sql.read_rows(conn, tenant, body["dataset"], columns)
        build_sql.find_rejections(conn, columns)
        rejected: list[Rejected] = conn.execute(
            "SELECT source_file, source_row, column_name, reason FROM build_rejected"
        ).fetchall()
        conn.rollback()

    expected = expected_from(result.checks)
    id_columns = {c.source_name for c in columns if c.part_of_id}
    assert counted(rejected, id_columns, expected) == expected


@pytest.mark.parametrize("stem", SEED_DESIGNS)
def test_the_build_rejects_exactly_what_the_checks_counted(seeded: Service, stem: str) -> None:
    tenant, dataset, version, result = approve_with_fixes(seeded, stem)

    job = seeded.build(dataset, version, tenant)
    items = seeded.all_rejected(dataset, version, tenant=tenant)

    rejected = [(i["source_file"], i["source_row"], i["column"], i["reason"]) for i in items]
    columns = get_version(seeded.pool, tenant, dataset, version).columns
    id_columns = {column["source_name"] for column in columns if column["part_of_id"]}
    expected = expected_from(result.checks)
    assert counted(rejected, id_columns, expected) == expected
    assert job["rows_received"] == job["rows_loaded"] + job["rows_rejected"]
