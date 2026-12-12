"""Decisions and approval blockers (openapi.yaml POST /suggestions and approve)."""

from __future__ import annotations

import pytest

from app.domain.checks import CheckName, CheckResult
from app.domain.decisions import DATA_CHECKS, JUDGEMENT_CHECKS, Decision, approval_blockers, decide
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
