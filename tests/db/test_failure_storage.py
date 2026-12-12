"""Stored failures stay bounded on a GV-attendance-sized suggestion (A1, A34): at most FAILURES_STORED_PER_CHECK
values per check, none for a column that never appears, and the counts stay exact."""

from __future__ import annotations

import time
import tracemalloc
from collections import Counter

from app.domain.design import parse_suggestion
from app.services import suggestions
from tests.db.building import Service
from tests.db.seed import seed_design

ABSENT_MEANINGS = (
    "student_name",
    "class",
    "section",
    "date_of_birth",
    "admission_date",
    "house",
    "class_teacher",
    "room",
    "class_strength",
    "subject",
    "exam",
    "exam_date",
    "marks",
    "max_marks",
    "remarks",
)
LIMIT = 100
ATTENDANCE_ROWS = 250_000
BAD_DATES = 125  # docs/data-recon.md: real dates in ISO format


def test_absent_required_columns_store_nothing_and_every_check_stays_within_the_cap(seeded: Service) -> None:
    """GV attendance's 250,000 rows, its real design, and 15 required columns no row has. Without the rules, each
    absent column would store 250,000 values (3.75 million in all). With them: none for those columns, at most
    LIMIT for any check, and the 125 bad dates capped at LIMIT."""
    tenant, body = seed_design("green_valley_attendance")
    body["columns"] += [
        {"source_name": f"Absent_{n}", "meaning": meaning, "type": "text", "can_be_empty": False, "part_of_id": False}
        for n, meaning in enumerate(ABSENT_MEANINGS)
    ]
    tracemalloc.start()
    started = time.perf_counter()
    try:
        result = suggestions.create(seeded.pool, tenant, parse_suggestion(body, tenant), store_limit=LIMIT)
        seconds = time.perf_counter() - started
        peak_mb = tracemalloc.get_traced_memory()[1] / 2**20
    finally:
        tracemalloc.stop()
    print(f"\n{ATTENDANCE_ROWS:,} rows, {len(body['columns'])} columns: {seconds:.1f} s, peak {peak_mb:.0f} MiB traced")  # noqa: T201  (shown with -s)

    checks = {(str(c.check), c.column): c for c in result.checks}
    for n in range(len(ABSENT_MEANINGS)):
        assert checks[("column_exists", f"Absent_{n}")].failed == 1
        assert checks[("not_empty", f"Absent_{n}")].failed == ATTENDANCE_ROWS  # counts stay exact
    assert checks[("type_cast", "Date")].failed == BAD_DATES
    stored: dict[int, int] = dict(
        seeded.conn.execute(
            "SELECT check_index, count(*) FROM check_failures WHERE suggestion_id = %s GROUP BY 1",
            (result.suggestion_id,),
        ).fetchall()
    )
    counted = {
        (row[0], row[1]): row[2:]
        for row in seeded.conn.execute(
            "SELECT check_name, column_name, failed, stored, capped FROM check_failure_counts WHERE suggestion_id = %s",
            (result.suggestion_id,),
        ).fetchall()
    }
    assert max(stored.values()) <= LIMIT
    assert all(counted[("not_empty", f"Absent_{n}")] == (ATTENDANCE_ROWS, 0, False) for n in range(15))
    assert counted[("type_cast", "Date")] == (BAD_DATES, LIMIT, True)
    assert sum(stored.values()) == sum(s for _, s, _ in counted.values())
    assert Counter(capped for *_, capped in counted.values())[True] >= 1
