"""Every public-test number, from the seed files themselves through the pure checks (docs/data-recon.md).

No database and no server: tests/golden/seed.py reads the .sql.gz files as the loader would load them. The recon found
the same numbers with SQL, so these tests also tie the Python checks to what PostgreSQL saw.
"""

from __future__ import annotations

import time
from collections.abc import Sequence

from app.domain.checks import CheckName, CheckResult, RawRow, run_checks
from app.domain.decisions import Decision, approval_blockers, decide
from app.domain.design import Column
from app.domain.versioning import ChangeType, diff
from tests.golden.conftest import Rows
from tests.suggestions import fixed, suggested

CN = CheckName
Results = dict[tuple[CheckName, str | None], CheckResult]


def checked(columns: Sequence[Column], rows: list[RawRow]) -> Results:
    results = run_checks(columns, rows, lambda failure: None)
    return {(result.check, result.column): result for result in results}


def decision(columns: Sequence[Column], results: Results, latest: Sequence[Column] | None = None) -> Decision:
    return decide(results.values(), diff(latest, columns))


def numbers(result: CheckResult) -> tuple[bool, int, int]:
    return result.passed, result.checked, result.failed


def sample(result: CheckResult) -> list[int]:
    return [ref.source_row for ref in result.sample_rows]


def failing(results: Results) -> set[tuple[CheckName, str | None]]:
    return {key for key, result in results.items() if not result.passed}


# -- Green Valley, term 1 ---------------------------------------------------------------------------------------


def test_gv_students_with_roll_no_as_integer(term1: Rows) -> None:
    columns = suggested(1, "green_valley", "students")

    results = checked(columns, term1[("green_valley", "students")])

    assert failing(results) == {(CN.LEADING_ZEROS, "Roll_No"), (CN.ID_UNIQUE, None)}
    assert numbers(results[(CN.LEADING_ZEROS, "Roll_No")]) == (False, 2001, 2001)
    assert numbers(results[(CN.ID_UNIQUE, None)]) == (False, 2001, 1)
    assert [(r.source_file, r.source_row) for r in results[(CN.ID_UNIQUE, None)].sample_rows] == [
        ("gv_students_2026.xlsx", 418)
    ]
    assert numbers(results[(CN.TYPE_CAST, "Roll_No")]) == (True, 2001, 0)
    assert numbers(results[(CN.DATE_AMBIGUOUS, "Date_of_Birth")]) == (True, 2001, 801)
    assert numbers(results[(CN.DATE_AMBIGUOUS, "Admission_Date")]) == (True, 2001, 1147)
    assert decision(columns, results) is Decision.NEEDS_REVIEW


def test_gv_students_with_roll_no_as_text_and_section_in_the_id(term1: Rows) -> None:
    columns = fixed("green_valley", "students")

    results = checked(columns, term1[("green_valley", "students")])

    assert failing(results) == set()
    assert numbers(results[(CN.ID_UNIQUE, None)]) == (True, 2001, 0)
    assert decision(columns, results) is Decision.APPROVED


def test_gv_classes(term1: Rows) -> None:
    columns = suggested(1, "green_valley", "classes")

    results = checked(columns, term1[("green_valley", "classes")])

    assert numbers(results[(CN.ID_UNIQUE, None)]) == (True, 40, 0)
    assert decision(columns, results) is Decision.APPROVED


def test_gv_attendance_has_125_bad_dates_in_250000_and_passes(term1: Rows) -> None:
    columns, rows = suggested(1, "green_valley", "attendance"), term1[("green_valley", "attendance")]

    started = time.perf_counter()
    results = checked(columns, rows)
    seconds = time.perf_counter() - started

    assert numbers(results[(CN.TYPE_CAST, "Date")]) == (True, 250_000, 125)
    assert sample(results[(CN.TYPE_CAST, "Date")]) == [3817, 7525, 7604, 9003, 9150, 12889, 13744, 14078, 14595, 17295]
    assert numbers(results[(CN.DATE_AMBIGUOUS, "Date")]) == (True, 249_875, 95_946)
    assert numbers(results[(CN.ID_UNIQUE, None)]) == (True, 250_000, 0)
    assert decision(columns, results) is Decision.APPROVED
    assert seconds < 30, (
        f"the 250,000-row pass took {seconds:.1f} s"
    )  # 0.9 s here; the bound only catches a pathological slowdown


def test_gv_exam_marks_with_marks_as_integer(term1: Rows) -> None:
    columns = suggested(1, "green_valley", "exam_marks")

    results = checked(columns, term1[("green_valley", "exam_marks")])

    marks = results[(CN.TYPE_CAST, "Marks")]
    assert numbers(marks) == (False, 20_000, 160)
    assert marks.failure_rate == 0.008
    assert sample(marks) == [225, 283, 391, 454, 529, 625, 633, 1002, 1035, 1311]
    assert numbers(results[(CN.ID_UNIQUE, None)]) == (False, 20_000, 18_000)
    assert sample(results[(CN.ID_UNIQUE, None)]) == [2, 3, 4, 5, 7, 8, 9, 10, 12, 13]
    assert numbers(results[(CN.LEADING_ZEROS, "Marks")]) == (True, 20_000, 0)
    assert numbers(results[(CN.LEADING_ZEROS, "Max_Marks")]) == (True, 20_000, 0)
    assert decision(columns, results) is Decision.NEEDS_REVIEW


def test_gv_exam_marks_with_ab_empty_and_subject_and_exam_in_the_id(term1: Rows) -> None:
    columns = fixed("green_valley", "exam_marks")

    results = checked(columns, term1[("green_valley", "exam_marks")])

    assert numbers(results[(CN.TYPE_CAST, "Marks")]) == (True, 19_840, 0)
    assert failing(results) == set()
    assert decision(columns, results) is Decision.APPROVED


# -- Sunrise, term 1 --------------------------------------------------------------------------------------------


def test_sunrise_students(term1: Rows) -> None:
    columns = suggested(1, "sunrise", "students")

    results = checked(columns, term1[("sunrise", "students")])

    assert numbers(results[(CN.TYPE_CAST, "DOB")]) == (True, 720, 0)
    assert numbers(results[(CN.DATE_AMBIGUOUS, "DOB")]) == (True, 720, 284)
    assert decision(columns, results) is Decision.APPROVED


def test_sunrise_classes_with_std_as_integer(term1: Rows) -> None:
    columns = suggested(1, "sunrise", "classes")

    results = checked(columns, term1[("sunrise", "classes")])

    assert failing(results) == {(CN.TYPE_CAST, "Std")}
    assert numbers(results[(CN.TYPE_CAST, "Std")]) == (False, 14, 2)
    assert sample(results[(CN.TYPE_CAST, "Std")]) == [1, 2]
    assert decision(columns, results) is Decision.NEEDS_REVIEW
    fixed_columns = fixed("sunrise", "classes")
    assert decision(fixed_columns, checked(fixed_columns, term1[("sunrise", "classes")])) is Decision.APPROVED


def test_sunrise_attendance(term1: Rows) -> None:
    columns = suggested(1, "sunrise", "attendance")

    results = checked(columns, term1[("sunrise", "attendance")])

    assert numbers(results[(CN.TYPE_CAST, "Att_Date")]) == (True, 90_000, 0)
    assert numbers(results[(CN.DATE_AMBIGUOUS, "Att_Date")]) == (True, 90_000, 34_560)
    assert numbers(results[(CN.TYPE_CAST, "Present?")]) == (True, 90_000, 0)
    assert decision(columns, results) is Decision.APPROVED


def test_sunrise_exam_marks_dates_all_ambiguous_and_95_blank_scores(term1: Rows) -> None:
    columns = suggested(1, "sunrise", "exam_marks")

    results = checked(columns, term1[("sunrise", "exam_marks")])

    assert failing(results) == {(CN.DATE_AMBIGUOUS, "Exam_Date"), (CN.NOT_EMPTY, "Score")}
    assert numbers(results[(CN.DATE_AMBIGUOUS, "Exam_Date")]) == (False, 8640, 8640)
    assert sample(results[(CN.DATE_AMBIGUOUS, "Exam_Date")]) == list(range(1, 11))
    assert numbers(results[(CN.NOT_EMPTY, "Score")]) == (False, 8640, 95)
    assert sample(results[(CN.NOT_EMPTY, "Score")]) == [22, 99, 651, 690, 716, 804, 881, 1166, 1183, 1207]
    assert numbers(results[(CN.TYPE_CAST, "Score")]) == (True, 8545, 0)
    assert decision(columns, results) is Decision.NEEDS_REVIEW
    fixed_results = checked(fixed("sunrise", "exam_marks"), term1[("sunrise", "exam_marks")])
    assert approval_blockers(fixed_results.values()) == ()  # what remains is date_ambiguous, which a person accepts


# -- term 2, loaded on top of term 1 ----------------------------------------------------------------------------


def test_term_2_gv_exam_marks_with_marks_as_decimal(term1_and_2: Rows) -> None:
    columns = suggested(2, "green_valley", "exam_marks")

    results = checked(columns, term1_and_2[("green_valley", "exam_marks")])

    assert numbers(results[(CN.TYPE_CAST, "Marks")]) == (True, 29_792, 0)
    assert numbers(results[(CN.ID_UNIQUE, None)]) == (True, 30_000, 0)
    assert failing(results) == set()
    latest = fixed("green_valley", "exam_marks")
    assert diff(latest, columns).change_type is ChangeType.TYPE_WIDENED
    assert decision(columns, results, latest) is Decision.APPROVED


def test_term_2_gv_students_add_house(term1_and_2: Rows) -> None:
    columns = suggested(2, "green_valley", "students")

    results = checked(columns, term1_and_2[("green_valley", "students")])

    assert numbers(results[(CN.ID_UNIQUE, None)]) == (True, 2051, 0)
    assert numbers(results[(CN.COLUMN_EXISTS, "House")]) == (True, 1, 0)
    latest = fixed("green_valley", "students")
    assert diff(latest, columns).change_type is ChangeType.COLUMN_ADDED
    assert decision(columns, results, latest) is Decision.APPROVED


def test_term_2_sunrise_attendance_without_att_date_in_the_id(term1_and_2: Rows) -> None:
    columns = suggested(2, "sunrise", "attendance")

    results = checked(columns, term1_and_2[("sunrise", "attendance")])

    assert numbers(results[(CN.ID_UNIQUE, None)]) == (False, 90_000, 89_280)
    assert decision(columns, results, suggested(1, "sunrise", "attendance")) is Decision.NEEDS_REVIEW


def test_term_2_sunrise_students_drop_dob(term1_and_2: Rows) -> None:
    columns = suggested(2, "sunrise", "students")

    results = checked(columns, term1_and_2[("sunrise", "students")])

    assert failing(results) == set()
    assert decision(columns, results, suggested(1, "sunrise", "students")) is Decision.NEEDS_REVIEW


def test_term_2_adds_rows_only_to_green_valley(term1: Rows, term1_and_2: Rows) -> None:
    before = {key: len(rows) for key, rows in term1.items()}

    added = {key: len(rows) - before.get(key, 0) for key, rows in term1_and_2.items()}

    assert {key: n for key, n in added.items() if n} == {
        ("green_valley", "exam_marks"): 10_000,
        ("green_valley", "students"): 50,
    }
