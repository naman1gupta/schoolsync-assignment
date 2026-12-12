"""Which columns activation compares (A2): numeric in both versions, by meaning; students only when both have ids."""

from __future__ import annotations

from app.domain.activation import compared_meanings, compares_students
from app.domain.casting import ColumnType
from app.domain.design import Column, Meaning


def col(meaning: Meaning, typ: ColumnType = ColumnType.INTEGER, source: str = "x") -> Column:
    return Column(source, meaning, typ, can_be_empty=True, part_of_id=False)


def test_a_meaning_numeric_in_both_versions_is_compared_whatever_its_source_column() -> None:
    active = [col(Meaning.MARKS, ColumnType.INTEGER, "Marks")]
    candidate = [col(Meaning.MARKS, ColumnType.DECIMAL, "Score")]

    assert compared_meanings(active, candidate) == [Meaning.MARKS]


def test_a_meaning_that_is_not_numeric_in_one_version_is_not_compared() -> None:
    active = [col(Meaning.MARKS, ColumnType.INTEGER), col(Meaning.MAX_MARKS, ColumnType.INTEGER)]
    candidate = [col(Meaning.MARKS, ColumnType.TEXT), col(Meaning.MAX_MARKS, ColumnType.DECIMAL)]

    assert compared_meanings(active, candidate) == [Meaning.MAX_MARKS]


def test_a_meaning_in_one_version_only_is_not_compared() -> None:
    assert compared_meanings([col(Meaning.MARKS)], [col(Meaning.CLASS_STRENGTH)]) == []


def test_meanings_come_in_the_enums_order_whatever_the_designs_order() -> None:
    both = [col(Meaning.MAX_MARKS), col(Meaning.MARKS), col(Meaning.CLASS_STRENGTH)]

    assert compared_meanings(both, list(reversed(both))) == [Meaning.CLASS_STRENGTH, Meaning.MARKS, Meaning.MAX_MARKS]


def test_students_are_compared_only_when_both_versions_have_a_student_id() -> None:
    with_ids = [col(Meaning.STUDENT_ID, ColumnType.TEXT), col(Meaning.MARKS)]
    without = [col(Meaning.MARKS)]

    assert compares_students(with_ids, with_ids)
    assert not compares_students(with_ids, without)
    assert not compares_students(without, with_ids)
