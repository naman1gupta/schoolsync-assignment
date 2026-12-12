"""Join checks on the real term 1 seed, built with the public kit's TERM1_FIXES: the brief's two join traps.

- GV exam_marks to students on student_id: roll 000417 appears twice in students (rows 417 and 418: sections A and C,
  everything else identical). Its 10 marks belong to one student, so joining on Roll_No would count them twice. The
  kit's fix (Section in the ID) loads both rows, so the duplicate survives the build; the join check catches it.
- Sunrise exam_marks to students: many marks per student, every one finds its student, so it is safe.

Each is also counted again in Python from the clean tables' values (tests/db/test_join_counts.py's oracle), so the
numbers don't rest on the SQL alone.
"""

from __future__ import annotations

from psycopg import sql

from app.db import clean, datasets
from app.domain.joins import parse_join_request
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
    result = joins.check(seeded.pool, left_tenant, parse_join_request(body)).model_dump()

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
    assert stats.repeated_right_matched == 1  # roll 000417, the one roll number entered twice
    rows = seeded.conn.execute(
        "SELECT source_row, row_data - 'Section', row_data ->> 'Section' FROM raw_records"
        " WHERE tenant_id = 'green_valley' AND dataset = 'students' AND row_data ->> 'Roll_No' = '000417'"
        " ORDER BY source_row"
    ).fetchall()
    assert [(row[0], row[2]) for row in rows] == [(417, "A"), (418, "C")]
    assert rows[0][1] == rows[1][1]  # one student entered twice: everything but Section is identical
    marks = seeded.conn.execute(
        "SELECT count(*) FROM raw_records WHERE tenant_id = 'green_valley' AND dataset = 'exam_marks'"
        " AND row_data ->> 'Roll_No' = '000417'"
    ).fetchone()
    assert marks == (10,)  # like every single student: 5 subjects x 2 exams


def test_sunrise_marks_to_students_is_safe(seeded: Service) -> None:
    result, stats = check(seeded, "sunrise", "exam_marks", "students")

    assert (result["kind"], result["match_rate"], result["double_counts"], result["decision"]) == (
        "many_to_one",
        1.0,
        False,
        "safe",
    )
    assert (result["left_unique"], result["right_unique"]) == (False, True)
    assert stats.unmatched_left == 0
