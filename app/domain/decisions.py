"""What a suggestion's check results and change mean: its decision, and what blocks a person's approval.

openapi.yaml POST /suggestions decides; POST /suggestions/{id}/approve says which failures a person may accept.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from enum import StrEnum
from typing import Final

from app.domain.checks import CheckName, CheckResult
from app.domain.versioning import Change


class Decision(StrEnum):
    """openapi.yaml SuggestionResult.decision."""

    APPROVED = "approved"
    NEEDS_REVIEW = "needs_review"
    REJECTED = "rejected"


DATA_CHECKS: Final = frozenset(
    {
        CheckName.COLUMN_EXISTS,
        CheckName.TYPE_CAST,
        CheckName.NOT_EMPTY,
        CheckName.ID_UNIQUE,
        CheckName.ID_NOT_EMPTY,
        CheckName.ID_PRESENT,
    }
)
"""openapi.yaml approve: "Data checks (column_exists, type_cast, not_empty, id_unique, id_not_empty, id_present) must
now pass." A person cannot wish these away: the data itself breaks them."""

JUDGEMENT_CHECKS: Final = frozenset({CheckName.LEADING_ZEROS, CheckName.DATE_AMBIGUOUS})
"""openapi.yaml approve: "Judgement checks (leading_zeros, date_ambiguous) ... are accepted by this approval." The data
could be right either way, and a person who knows the school decides."""


def decide(results: Iterable[CheckResult], change: Change) -> Decision:
    """openapi.yaml POST /suggestions:
    - "rejected if a suggested column appears in none of the dataset's raw rows" (column_exists fails, and only that);
    - "needs_review if any other check fails, or if the change from the latest version needs a person";
    - "approved otherwise".
    """
    failed = {result.check for result in results if not result.passed}
    if CheckName.COLUMN_EXISTS in failed:
        return Decision.REJECTED
    if failed or change.needs_person:
        return Decision.NEEDS_REVIEW
    return Decision.APPROVED


def approval_blockers(results: Iterable[CheckResult]) -> tuple[CheckResult, ...]:
    """The failures that refuse an approval with a 409: failing data checks. Failing judgement checks and a change that
    needs a person are what the approval accepts, so they block nothing."""
    return tuple(result for result in results if not result.passed and result.check in DATA_CHECKS)


_WHY: Final[Mapping[CheckName, str]] = {
    CheckName.COLUMN_EXISTS: "no raw row has this column",
    CheckName.TYPE_CAST: "{failed:,} of {checked:,} values do not convert (more than 1 in 1,000)",
    CheckName.LEADING_ZEROS: "{failed:,} of {checked:,} values have a leading zero that a number would drop",
    CheckName.DATE_AMBIGUOUS: "all {checked:,} dates also read as dates with day and month swapped",
    CheckName.NOT_EMPTY: "{failed:,} of {checked:,} rows are empty",
    CheckName.ID_PRESENT: "no column is part of the ID",
    CheckName.ID_NOT_EMPTY: "{failed:,} of {checked:,} rows have an empty ID part",
    CheckName.ID_UNIQUE: "{failed:,} of {checked:,} rows repeat an earlier row's ID",
}


def review_reasons(results: Iterable[CheckResult], change: Change) -> tuple[str, ...]:
    """Why a suggestion isn't approved by itself: each failing check with its numbers, in result order, then each
    reason the change needs a person. Empty exactly when decide() says approved.

    The contract's SuggestionResult has exactly six keys and no place for these, so they are stored on the suggestion,
    logged with the decision, and shown in the version's `changes` once a person approves (approved_changes).
    docs/api-notes.md proposes a `review_reasons` field instead."""
    failing = []
    for result in results:
        if not result.passed:
            where = f"{result.check} on {result.column}" if result.column is not None else str(result.check)
            why = _WHY[result.check].format(failed=result.failed, checked=result.checked)
            failing.append(f"{where}: {why}")
    return (*failing, *change.reasons)


def approved_changes(change: Change, accepted: Sequence[str], approved_by: str | None) -> str:
    """A version's `changes` when a person's approval saved it: what changes, who approved it, and what they accepted
    (the review reasons of the approval's own check run)."""
    who = approved_by or "a person"
    if not accepted:
        return f"{change.summary} Approved by {who}."
    return f"{change.summary} Approved by {who}, accepting: {'; '.join(accepted)}."
