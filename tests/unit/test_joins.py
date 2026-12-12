"""Judging a join (openapi.yaml POST /joins/check; A17)."""

from __future__ import annotations

import pytest

from app.domain.joins import JoinCheck, JoinCounts, JoinDecision, JoinKind, join_kind, judge, match_rate


def counts(left_values: int = 100, matched: int = 100, double_counts: bool = False) -> JoinCounts:
    return JoinCounts(
        left_rows=left_values + 5,
        right_rows=50,
        left_unique=False,
        right_unique=True,
        left_values=left_values,
        matched=matched,
        double_counts=double_counts,
    )


@pytest.mark.parametrize(
    ("left_unique", "right_unique", "kind"),
    [
        (True, True, JoinKind.ONE_TO_ONE),
        (False, True, JoinKind.MANY_TO_ONE),
        (True, False, JoinKind.ONE_TO_MANY),
        (False, False, JoinKind.MANY_TO_MANY),
    ],
)
def test_kind_comes_from_the_two_uniqueness_flags(left_unique: bool, right_unique: bool, kind: JoinKind) -> None:
    assert join_kind(left_unique, right_unique) is kind


@pytest.mark.parametrize(
    ("left_values", "matched", "double_counts", "decision"),
    [
        pytest.param(1000, 950, False, JoinDecision.SAFE, id="exactly 95 percent"),
        pytest.param(20, 19, False, JoinDecision.SAFE, id="19 of 20"),
        pytest.param(1000, 949, False, JoinDecision.UNSAFE, id="94.9 percent"),
        pytest.param(19, 18, False, JoinDecision.UNSAFE, id="18 of 19"),
        pytest.param(100, 100, True, JoinDecision.UNSAFE, id="a full match that double counts"),
        pytest.param(0, 0, False, JoinDecision.UNSAFE, id="no left values"),
    ],
)
def test_safe_needs_no_double_counting_and_a_match_rate_of_at_least_95_percent(
    left_values: int, matched: int, double_counts: bool, decision: JoinDecision
) -> None:
    assert judge(counts(left_values, matched, double_counts)).decision is decision


def test_no_left_values_means_match_rate_zero_and_unsafe() -> None:
    """A17: 0/0 must neither crash nor read as 100%."""
    result = judge(counts(left_values=0, matched=0))

    assert (result.match_rate, result.decision) == (0.0, JoinDecision.UNSAFE)
    assert match_rate(19, 20) == 0.95


def test_judge_reports_every_field() -> None:
    assert judge(counts(8640, 8640)) == JoinCheck(
        left_rows=8645,
        right_rows=50,
        left_unique=False,
        right_unique=True,
        match_rate=1.0,
        kind=JoinKind.MANY_TO_ONE,
        double_counts=False,
        decision=JoinDecision.SAFE,
    )


@pytest.mark.parametrize(
    ("left_rows", "right_rows", "left_values", "matched"),
    [(10, 10, 5, 6), (10, 10, 11, 5), (10, -1, 5, 5), (10, 10, 5, -1)],
    ids=["more matched than values", "more values than rows", "negative rows", "negative matches"],
)
def test_impossible_counts_are_a_bug(left_rows: int, right_rows: int, left_values: int, matched: int) -> None:
    with pytest.raises(ValueError, match="impossible join counts"):
        JoinCounts(left_rows, right_rows, True, True, left_values, matched, False)
