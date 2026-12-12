"""Which columns activation compares (A2). Pure: the SQL that does the comparing is in app/db/activation.py."""

from __future__ import annotations

from collections.abc import Sequence

from app.domain.casting import ColumnType
from app.domain.design import Column, Meaning

NUMERIC = frozenset({ColumnType.INTEGER, ColumnType.DECIMAL})


def compared_meanings(active: Sequence[Column], candidate: Sequence[Column]) -> list[Meaning]:
    """Meanings that are an integer or decimal column in both versions, in the enum's order (so a refusal names the
    same column first whatever order the designs list them in). openapi.yaml: "the sum of any integer or decimal
    column present in both (same meaning)". A meaning that is numeric in one version and text or date in the other has
    no sum in both, so it is not compared (A2)."""
    numeric = {c.meaning for c in active if c.type in NUMERIC} & {c.meaning for c in candidate if c.type in NUMERIC}
    return [meaning for meaning in Meaning if meaning in numeric]


def compares_students(active: Sequence[Column], candidate: Sequence[Column]) -> bool:
    """A2 rule 3 applies when both versions have a student_id column."""
    return any(c.meaning is Meaning.STUDENT_ID for c in active) and any(
        c.meaning is Meaning.STUDENT_ID for c in candidate
    )
