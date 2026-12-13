"""Decisions and approval blockers (openapi.yaml POST /suggestions and approve)."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain.checks import CheckName, CheckResult
from app.domain.decisions import (
    DATA_CHECKS,
    JUDGEMENT_CHECKS,
    Decision,
    approval_blockers,
    approved_changes,
    decide,
    review_reasons,
)
from app.domain.versioning import Change, ChangeType

NO_PERSON = Change(ChangeType.COLUMN_ADDED, False, (), "Adds House.")
PERSON = Change(ChangeType.OTHER, True, ("other",), "...")


def result(check: CheckName, passed: bool) -> CheckResult:
    return CheckResult(check, None, passed, 1, 0 if passed else 1, ())


def failing(*checks: CheckName) -> list[CheckResult]:
    return [result(check, check not in checks) for check in CheckName]


@pytest.mark.parametrize(
    ("results", "change", "decision"),
    [
        pytest.param(failing(), NO_PERSON, Decision.APPROVED, id="all pass, no person"),
        pytest.param(failing(), PERSON, Decision.NEEDS_REVIEW, id="all pass, the change needs a person"),
        pytest.param(failing(CheckName.LEADING_ZEROS), NO_PERSON, Decision.NEEDS_REVIEW, id="a judgement check fails"),
        pytest.param(failing(CheckName.ID_UNIQUE), NO_PERSON, Decision.NEEDS_REVIEW, id="a data check fails"),
        pytest.param(failing(CheckName.COLUMN_EXISTS), NO_PERSON, Decision.REJECTED, id="column_exists fails"),
        pytest.param(
            failing(CheckName.COLUMN_EXISTS, CheckName.TYPE_CAST, CheckName.DATE_AMBIGUOUS),
            PERSON,
            Decision.REJECTED,
            id="column_exists fails among others",
        ),
    ],
)
def test_decide(results: list[CheckResult], change: Change, decision: Decision) -> None:
    assert decide(results, change) is decision


def test_an_identical_design_with_passing_checks_is_approved() -> None:
    assert decide(failing(), Change(None, False, (), "Identical.")) is Decision.APPROVED


def test_only_failing_data_checks_block_an_approval() -> None:
    results = failing(CheckName.LEADING_ZEROS, CheckName.DATE_AMBIGUOUS, CheckName.TYPE_CAST, CheckName.ID_UNIQUE)

    assert [r.check for r in approval_blockers(results)] == [CheckName.TYPE_CAST, CheckName.ID_UNIQUE]
    assert approval_blockers(failing(CheckName.LEADING_ZEROS, CheckName.DATE_AMBIGUOUS)) == ()


def test_every_check_is_a_data_check_or_a_judgement_check() -> None:
    assert set(CheckName) == DATA_CHECKS | JUDGEMENT_CHECKS
    assert not DATA_CHECKS & JUDGEMENT_CHECKS


# -- why a person is needed -------------------------------------------------------------------------------------

REASONS = {
    CheckName.COLUMN_EXISTS: "column_exists on House: no raw row has this column",
    CheckName.TYPE_CAST: "type_cast on Marks: 160 of 20,000 values do not convert (more than 1 in 1,000)",
    CheckName.LEADING_ZEROS: (
        "leading_zeros on Roll_No: 2,001 of 2,001 values have a leading zero that a number would drop"
    ),
    CheckName.DATE_AMBIGUOUS: (
        "date_ambiguous on Exam_Date: all 1,200 dates also read as dates with day and month swapped"
    ),
    CheckName.NOT_EMPTY: "not_empty on Score: 95 of 20,000 rows are empty",
    CheckName.ID_PRESENT: "id_present: no column is part of the ID",
    CheckName.ID_NOT_EMPTY: "id_not_empty: 3 of 100 rows have an empty ID part",
    CheckName.ID_UNIQUE: "id_unique: 1 of 2,001 rows repeat an earlier row's ID",
}
FAILED = {
    CheckName.COLUMN_EXISTS: CheckResult(CheckName.COLUMN_EXISTS, "House", False, 1, 1, ()),
    CheckName.TYPE_CAST: CheckResult(CheckName.TYPE_CAST, "Marks", False, 20_000, 160, ()),
    CheckName.LEADING_ZEROS: CheckResult(CheckName.LEADING_ZEROS, "Roll_No", False, 2_001, 2_001, ()),
    CheckName.DATE_AMBIGUOUS: CheckResult(CheckName.DATE_AMBIGUOUS, "Exam_Date", False, 1_200, 1_200, ()),
    CheckName.NOT_EMPTY: CheckResult(CheckName.NOT_EMPTY, "Score", False, 20_000, 95, ()),
    CheckName.ID_PRESENT: CheckResult(CheckName.ID_PRESENT, None, False, 1, 1, ()),
    CheckName.ID_NOT_EMPTY: CheckResult(CheckName.ID_NOT_EMPTY, None, False, 100, 3, ()),
    CheckName.ID_UNIQUE: CheckResult(CheckName.ID_UNIQUE, None, False, 2_001, 1, ()),
}


@pytest.mark.parametrize("check", list(CheckName))
def test_each_failing_check_says_where_and_how_much(check: CheckName) -> None:
    assert review_reasons([result(CheckName.ID_PRESENT, True), FAILED[check]], NO_PERSON) == (REASONS[check],)


def test_failing_checks_come_first_then_the_change_reasons() -> None:
    results = [FAILED[CheckName.LEADING_ZEROS], result(CheckName.TYPE_CAST, True), FAILED[CheckName.ID_UNIQUE]]

    assert review_reasons(results, PERSON) == (REASONS[CheckName.LEADING_ZEROS], REASONS[CheckName.ID_UNIQUE], "other")


@given(st.sets(st.sampled_from(list(CheckName))), st.booleans())
def test_there_are_reasons_exactly_when_the_decision_is_not_approved(failed: set[CheckName], person: bool) -> None:
    results = failing(*failed)
    change = PERSON if person else NO_PERSON

    assert (review_reasons(results, change) == ()) is (decide(results, change) is Decision.APPROVED)


def test_an_approved_version_says_who_accepted_what() -> None:
    change = Change(ChangeType.COLUMN_REMOVED, True, ("it removes DOB, which could not be empty",), "Removes DOB.")

    assert approved_changes(change, change.reasons, "ms.rao") == (
        "Removes DOB. Approved by ms.rao, accepting: it removes DOB, which could not be empty."
    )
    assert approved_changes(NO_PERSON, (), None) == "Adds House. Approved by a person."
