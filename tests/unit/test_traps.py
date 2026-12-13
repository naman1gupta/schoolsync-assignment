"""One test per trap of the seed (docs/data-recon.md section 1), on a few synthetic rows shaped like the real data.

Each uses the real suggestion files and the approvals a person makes in the public kit (tests/suggestions.py). The
full-size numbers (2001, 125 of 250,000, ...) are pinned against the seed itself in tests/golden.
"""

from __future__ import annotations

from collections.abc import Sequence

from app.domain.checks import CheckName, CheckResult, RawRow, RowRef, run_checks
from app.domain.decisions import Decision, approval_blockers, decide
from app.domain.design import Column
from app.domain.joins import JoinCounts, JoinDecision, JoinKind, judge
from app.domain.versioning import ChangeType, diff
from tests.suggestions import fixed, suggested

CN = CheckName


def check(
    columns: Sequence[Column], values: Sequence[dict[str, str]], source_file: str = "test.xlsx", first_row: int = 1
) -> tuple[Decision, dict[tuple[CN, str | None], CheckResult]]:
    """The decision for a first version of `columns` over these rows, and its results by (check, column)."""
    rows = [RawRow(RowRef(source_file, first_row + n, n + 1), value) for n, value in enumerate(values)]
    results = run_checks(columns, rows, lambda failure: None)
    return decide(results, diff(None, columns)), {(r.check, r.column): r for r in results}


def failing(results: dict[tuple[CN, str | None], CheckResult]) -> set[tuple[CN, str | None]]:
    return {key for key, result in results.items() if not result.passed}


# -- GV students ------------------------------------------------------------------------------------------------


def gv_students() -> list[dict[str, str]]:
    """Rows 415 to 419 of gv_students_2026.xlsx in miniature: one student, Anika Patel (roll 000417), is entered
    twice, in sections A and C, with everything else identical."""
    people = [("000415", "A"), ("000416", "A"), ("000417", "A"), ("000417", "C"), ("000418", "C")]
    return [
        {
            "Roll_No": roll,
            "Name": "Anika Patel" if roll == "000417" else f"Student {roll}",
            "Class": "4",
            "Section": section,
            "Date_of_Birth": "18/09/2016",
            "Admission_Date": "15/06/2022",
        }
        for roll, section in people
    ]


def test_roll_no_typed_as_integer_needs_a_person() -> None:
    decision, results = check(suggested(1, "green_valley", "students"), gv_students(), "gv_students_2026.xlsx", 415)

    assert decision is Decision.NEEDS_REVIEW
    assert failing(results) == {(CN.LEADING_ZEROS, "Roll_No"), (CN.ID_UNIQUE, None)}
    assert results[(CN.LEADING_ZEROS, "Roll_No")].failed == 5  # every Roll_No: 2001 in the seed
    assert [(r.source_file, r.source_row) for r in results[(CN.ID_UNIQUE, None)].sample_rows] == [
        ("gv_students_2026.xlsx", 418)
    ]


def test_roll_no_as_text_with_section_in_the_id_is_approved() -> None:
    decision, results = check(fixed("green_valley", "students"), gv_students(), "gv_students_2026.xlsx", 415)

    assert failing(results) == set()
    assert decision is Decision.APPROVED


# -- GV attendance ----------------------------------------------------------------------------------------------


def test_a_few_iso_dates_in_attendance_still_pass_type_cast() -> None:
    """1 in 1,000 here; 125 in 250,000 in the seed. Both within 0.1%, so the suggestion is approved as it is."""
    values = [{"Roll_No": f"{n:06d}", "Date": f"{13 + n % 15:02d}/06/2026", "Status": "P"} for n in range(1, 1001)]
    values[499]["Date"] = "2026-06-16"

    decision, results = check(suggested(1, "green_valley", "attendance"), values)

    assert decision is Decision.APPROVED
    type_cast = results[(CN.TYPE_CAST, "Date")]
    assert (type_cast.passed, type_cast.checked, type_cast.failed) == (True, 1000, 1)
    assert [r.source_row for r in type_cast.sample_rows] == [500]


# -- GV exam_marks ----------------------------------------------------------------------------------------------


def gv_marks() -> list[dict[str, str]]:
    """25 students x 5 subjects in one exam: 125 rows, one of them absent ("AB"): 0.008, as in the seed."""
    subjects = ["English", "Hindi", "Maths", "Science", "Social"]
    values = [
        {"Roll_No": f"{s:06d}", "Subject": subject, "Exam": "Term 1", "Marks": str(40 + s), "Max_Marks": "100"}
        for s in range(1, 26)
        for subject in subjects
    ]
    values[7]["Marks"] = "AB"
    return values


def test_absent_marks_fail_an_integer_cast_until_ab_counts_as_empty() -> None:
    decision, results = check(suggested(1, "green_valley", "exam_marks"), gv_marks())

    assert decision is Decision.NEEDS_REVIEW
    type_cast = results[(CN.TYPE_CAST, "Marks")]
    assert (type_cast.passed, type_cast.failed, type_cast.failure_rate) == (False, 1, 0.008)

    decision, results = check(fixed("green_valley", "exam_marks"), gv_marks())

    assert results[(CN.TYPE_CAST, "Marks")].checked == 124
    assert failing(results) == set()
    assert decision is Decision.APPROVED


def test_exam_marks_need_subject_and_exam_in_the_id() -> None:
    _, results = check(suggested(1, "green_valley", "exam_marks"), gv_marks())

    assert results[(CN.ID_UNIQUE, None)].failed == 100  # Roll_No alone repeats: 18,000 of 20,000 in the seed


# -- Sunrise exam_marks -----------------------------------------------------------------------------------------


def sunrise_marks() -> list[dict[str, str]]:
    """Exam dates 06/07/2026 to 11/07/2026, every one readable both ways; two blank scores."""
    values = [
        {
            "Admission No": f"SA-{1000 + n}",
            "Subject": subject,
            "Exam": "Unit Test 1",
            "Exam_Date": f"{6 + i:02d}/07/2026",
            "Score": str(50 + n),
            "Remarks": "",
        }
        for n in range(1, 5)
        for i, subject in enumerate(["English", "Hindi", "Maths", "Science", "Social", "Computer"])
    ]
    values[3]["Score"] = values[17]["Score"] = ""
    return values


def test_exam_dates_that_are_all_ambiguous_need_a_person_who_may_accept_them() -> None:
    decision, results = check(fixed("sunrise", "exam_marks"), sunrise_marks())

    assert decision is Decision.NEEDS_REVIEW
    assert failing(results) == {(CN.DATE_AMBIGUOUS, "Exam_Date")}
    assert approval_blockers(results.values()) == ()  # a judgement check: the approval accepts it


def test_blank_scores_fail_not_empty_until_score_may_be_empty() -> None:
    _, results = check(suggested(1, "sunrise", "exam_marks"), sunrise_marks())

    not_empty = results[(CN.NOT_EMPTY, "Score")]
    assert (not_empty.passed, not_empty.failed) == (False, 2)  # 95 in the seed
    assert [r.check for r in approval_blockers(results.values())] == [CN.NOT_EMPTY]

    _, results = check(fixed("sunrise", "exam_marks"), sunrise_marks())

    assert (CN.NOT_EMPTY, "Score") not in results


# -- Sunrise classes --------------------------------------------------------------------------------------------


def test_std_typed_as_integer_fails_on_lkg_and_ukg() -> None:
    values = [
        {"Std": std, "Class Teacher": "Ms Rao", "Strength": "30"} for std in ["LKG", "UKG", *map(str, range(1, 13))]
    ]

    decision, results = check(suggested(1, "sunrise", "classes"), values)

    type_cast = results[(CN.TYPE_CAST, "Std")]
    assert (type_cast.passed, type_cast.checked, type_cast.failed) == (False, 14, 2)
    assert [r.source_row for r in type_cast.sample_rows] == [1, 2]
    assert decision is Decision.NEEDS_REVIEW

    decision, _ = check(fixed("sunrise", "classes"), values)

    assert decision is Decision.APPROVED


# -- joins ------------------------------------------------------------------------------------------------------


def test_joining_gv_marks_to_students_on_student_id_double_counts() -> None:
    """Roll 000417 appears twice in students (sections A and C, everything else identical); its 10 marks belong to one
    student, so joining on Roll_No would count each of them twice."""
    counts = JoinCounts(20_000, 2_001, False, False, left_values=20_000, matched=20_000, double_counts=True)

    result = judge(counts)

    assert (result.right_unique, result.double_counts, result.kind) == (False, True, JoinKind.MANY_TO_MANY)
    assert result.decision is JoinDecision.UNSAFE


def test_joining_sunrise_marks_to_students_is_safe() -> None:
    result = judge(JoinCounts(8_640, 720, False, True, left_values=8_640, matched=8_640, double_counts=False))

    assert (result.kind, result.match_rate, result.decision) == (JoinKind.MANY_TO_ONE, 1.0, JoinDecision.SAFE)


# -- term 2 -----------------------------------------------------------------------------------------------------


def test_marks_from_integer_to_decimal_is_type_widened_and_needs_no_person() -> None:
    change = diff(fixed("green_valley", "exam_marks"), suggested(2, "green_valley", "exam_marks"))

    assert (change.change_type, change.needs_person) == (ChangeType.TYPE_WIDENED, False)
    assert change.summary == "Changes Marks: type from integer to decimal."


def test_adding_house_is_column_added_and_needs_no_person() -> None:
    change = diff(fixed("green_valley", "students"), suggested(2, "green_valley", "students"))

    assert (change.change_type, change.needs_person, change.summary) == (ChangeType.COLUMN_ADDED, False, "Adds House.")


def test_dropping_the_required_dob_needs_a_person() -> None:
    change = diff(suggested(1, "sunrise", "students"), suggested(2, "sunrise", "students"))

    assert (change.change_type, change.needs_person) == (ChangeType.COLUMN_REMOVED, True)
    assert change.reasons == ("it removes DOB, which could not be empty",)


def test_dropping_att_date_from_the_id_needs_a_person_and_the_id_repeats() -> None:
    term1, term2 = suggested(1, "sunrise", "attendance"), suggested(2, "sunrise", "attendance")

    change = diff(term1, term2)

    assert change.needs_person
    assert "the ID changes from Admission No + Att_Date to Admission No" in change.reasons
    values = [{"Admission No": "SA-1001", "Att_Date": f"{d:02d}-07-2026", "Present?": "Y"} for d in range(13, 16)]
    _, results = check(term2, values)
    assert results[(CN.ID_UNIQUE, None)].failed == 2  # 89,280 of 90,000 in the seed
