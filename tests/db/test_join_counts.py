"""app/db/clean.py join_counts against the definitions, applied literally in Python.

The SQL counts from per-value aggregates; `oracle` below reads every value one by one, the way the contract words
each field. Hypothesis feeds both the same columns: small value sets, so values repeat, match and miss often, with
NULL (an empty value) mixed in.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Hashable, Sequence

import psycopg
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from psycopg import sql

from app.db import clean
from app.domain.joins import JoinCounts

LEFT, RIGHT = sql.Identifier("join_left"), sql.Identifier("join_right")
SETTINGS = settings(max_examples=80, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])


def oracle(left: Sequence[Hashable | None], right: Sequence[Hashable | None]) -> JoinCounts:
    """Each field as openapi.yaml words it. None is an empty value."""
    right_counts = Counter(value for value in right if value is not None)
    left_present = [value for value in left if value is not None]
    left_counts = Counter(left_present)
    matching = [value for value in left_present if right_counts[value] >= 1]  # left rows that find a right row
    return JoinCounts(
        left_rows=len(left),
        right_rows=len(right),
        left_unique=all(n == 1 for n in left_counts.values()),  # "no non-empty value repeats on that side"
        right_unique=all(n == 1 for n in right_counts.values()),
        left_values=len(left_present),
        matched=len(matching),
        double_counts=any(right_counts[value] > 1 for value in matching),  # "some left row matches more than one"
    )


def load(conn: psycopg.Connection, kind: str, left: Sequence[object], right: Sequence[object]) -> None:
    for table, values in ((LEFT, left), (RIGHT, right)):
        conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(table))
        conn.execute(sql.SQL("CREATE TEMP TABLE {} (student_id {})").format(table, sql.SQL(kind)))
        with conn.cursor().copy(sql.SQL("COPY {} (student_id) FROM STDIN").format(table)) as copy:
            for value in values:
                copy.write_row((value,))


INTEGERS = st.lists(st.none() | st.integers(-2, 3), max_size=12)
TEXTS = st.lists(st.none() | st.sampled_from(["a", "A", "b", "B ", "é"]), max_size=12)


@SETTINGS
@given(left=INTEGERS, right=INTEGERS)
def test_integer_columns_count_as_the_definitions_say(
    conn: psycopg.Connection, left: list[int | None], right: list[int | None]
) -> None:
    load(conn, "bigint", left, right)
    assert clean.join_counts(conn, LEFT, "student_id", RIGHT, "student_id").counts == oracle(left, right)


@SETTINGS
@given(left=TEXTS, right=TEXTS)
def test_text_columns_compare_exactly(
    conn: psycopg.Connection, left: list[str | None], right: list[str | None]
) -> None:
    """Case matters and nothing is trimmed here: text was trimmed when the clean table was loaded."""
    load(conn, "text", left, right)
    assert clean.join_counts(conn, LEFT, "student_id", RIGHT, "student_id").counts == oracle(left, right)


@SETTINGS
@given(values=INTEGERS)
def test_a_self_join_counts_one_table_against_itself(conn: psycopg.Connection, values: list[int | None]) -> None:
    load(conn, "bigint", values, [])
    assert clean.join_counts(conn, LEFT, "student_id", LEFT, "student_id").counts == oracle(values, values)


def test_the_log_counts_distinct_matched_repeats_and_unmatched_left_values(conn: psycopg.Connection) -> None:
    left = [*range(1, 31), None, None]
    right = [1, 1, 2, 3, 3, 4, *[n for n in range(5, 18) for _ in (0, 1)], 99, 99]  # 99 repeats but is never matched
    load(conn, "bigint", left, right)

    stats = clean.join_counts(conn, LEFT, "student_id", RIGHT, "student_id")

    assert stats.repeated_right_matched == 15  # 1, 3 and 5 to 17; 99 repeats but is never matched
    assert stats.unmatched_left == 13  # 18 to 30; the two empty values never count
    assert stats.counts == oracle(left, right)
