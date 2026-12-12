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

import ast
import json
from collections import Counter
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from app.api.schemas import CheckResultOut
from app.config import ROOT, Settings
from app.db import builds as build_sql
from app.db.pool import open_pool
from app.domain.design import parse_suggestion
from app.services import suggestions
from app.services.versions import get_version
from scripts import testdb
from tests.db.building import Service

SEED_DESIGNS = sorted(path.stem for path in (ROOT / "suggestions" / "term_1").glob("*.json"))
TENANTS = ("green_valley", "sunrise")

Counts = dict[tuple[str, str | None], int]
Rejected = tuple[str, int, str | None, str]


def term1_fixes() -> dict[tuple[str, str], list[dict[str, Any]]]:
    tree = ast.parse((ROOT / "tests" / "public" / "conftest.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "TERM1_FIXES" for t in node.targets):
            fixes: dict[tuple[str, str], list[dict[str, Any]]] = ast.literal_eval(node.value)
            return fixes
    raise AssertionError("TERM1_FIXES not found in tests/public/conftest.py")


@pytest.fixture(scope="module")
def seeded(db_url: str) -> Iterator[Service]:
    testdb.reset(db_url)
    testdb.migrate(db_url)
    testdb.load_seed(db_url, 1)
    settings = Settings(_env_file=None, database_url=db_url)
    service = Service(db_url, open_pool(settings), settings)
    try:
        yield service
    finally:
        service.close()


def seed_design(stem: str) -> tuple[str, dict[str, Any]]:
    """(tenant, suggestion body) of a term 1 seed suggestion file such as green_valley_exam_marks."""
    tenant = next(t for t in TENANTS if stem.startswith(f"{t}_"))
    design = json.loads((ROOT / "suggestions" / "term_1" / f"{stem}.json").read_text(encoding="utf-8"))
    return tenant, {"dataset": stem.removeprefix(f"{tenant}_"), "columns": design["columns"]}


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
    tenant, body = seed_design(stem)
    dataset = body["dataset"]
    result = suggestions.create(seeded.pool, tenant, json.dumps(body).encode())
    if result.decision != "approved":
        approval = {"approved_by": "tests", "columns": term1_fixes().get((tenant, dataset), [])}
        result = suggestions.approve(seeded.pool, tenant, result.suggestion_id, json.dumps(approval).encode())
    assert result.decision == "approved", result.checks
    assert result.version is not None

    job = seeded.build(dataset, result.version, tenant)
    items = seeded.all_rejected(dataset, result.version, tenant=tenant)

    rejected = [(i["source_file"], i["source_row"], i["column"], i["reason"]) for i in items]
    columns = get_version(seeded.pool, tenant, dataset, result.version).columns
    id_columns = {column["source_name"] for column in columns if column["part_of_id"]}
    expected = expected_from(result.checks)
    assert counted(rejected, id_columns, expected) == expected
    assert job["rows_received"] == job["rows_loaded"] + job["rows_rejected"]
