"""Join checks on the real term 1 seed, built with the public kit's TERM1_FIXES: the brief's two join traps.

- GV exam_marks to students on student_id: roll 000417 belongs to two students (students rows 417 and 418, in
  different sections), so the right side repeats a value the marks match. Joining would count those marks twice.
- Sunrise exam_marks to students: many marks per student, every one finds its student, so it is safe.

Each is also counted again in Python from the clean tables' values (tests/db/test_join_counts.py's oracle), so the
numbers don't rest on the SQL alone.
"""

from __future__ import annotations

import json

from psycopg import sql

from app.db import clean, datasets
from app.services import joins
from tests.db.building import Service
from tests.db.seed import built
from tests.db.test_join_counts import oracle


def check(seeded: Service, tenant: str, left: str, right: str) -> tuple[dict[str, object], clean.JoinStats]:
    left_tenant, left_dataset, left_version = built(seeded, f"{tenant}_{left}")
    _tenant, right_dataset, right_version = built(seeded, f"{tenant}_{right}")
    body = {
        "left": {"dataset": left_dataset, "column": "student_id"},
        "right": {"dataset": right_dataset, "column": "student_id"},
    }
    result = joins.check(seeded.pool, left_tenant, json.dumps(body).encode()).model_dump()

    tables = []
    for dataset, version in ((left_dataset, left_version), (right_dataset, right_version)):
        dataset_id = datasets.find(seeded.conn, tenant, dataset)
        assert dataset_id is not None
        tables.append(clean.clean_table(dataset_id, version))
    stats = clean.join_counts(seeded.conn, tables[0], "student_id", tables[1], "student_id")
    values = [
        [row[0] for row in seeded.conn.execute(sql.SQL("SELECT student_id FROM {}").format(table))] for table in tables
    ]
    assert stats.counts == oracle(values[0], values[1])
    return result, stats


def test_gv_marks_to_students_would_double_count(seeded: Service) -> None:
    result, stats = check(seeded, "green_valley", "exam_marks", "students")

    assert (result["right_unique"], result["double_counts"], result["decision"]) == (False, True, "unsafe")
    assert result["kind"] == "many_to_many"
    assert stats.repeated_right_matched == ["000417"]  # the one roll number two students share
    rows = seeded.conn.execute(
        "SELECT source_row FROM raw_records WHERE tenant_id = 'green_valley' AND dataset = 'students'"
        " AND row_data ->> 'Roll_No' = '000417' ORDER BY source_row"
    ).fetchall()
    assert rows == [(417,), (418,)]


def test_sunrise_marks_to_students_is_safe(seeded: Service) -> None:
    result, stats = check(seeded, "sunrise", "exam_marks", "students")

    assert (result["kind"], result["match_rate"], result["double_counts"], result["decision"]) == (
        "many_to_one",
        1.0,
        False,
        "safe",
    )
    assert (result["left_unique"], result["right_unique"]) == (False, True)
    assert stats.unmatched_left == []
