"""The eight checks, passing and failing (openapi.yaml CheckResult; decisions 3 and 4; A3 to A6, A20)."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from datetime import date

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain.casting import ColumnType
from app.domain.checks import (
    PASSES,
    SAMPLE_SIZE,
    CheckName,
    CheckResult,
    Failure,
    RawRow,
    RowOrderError,
    RowRef,
    at_most_one_in_a_thousand,
    not_all_ambiguous,
    run_checks,
)
from app.domain.design import Column, Meaning

CN = CheckName
Values = Mapping[str, str | None]


def col(
    name: str,
    type_: ColumnType = ColumnType.TEXT,
    *,
    required: bool = False,
    id_: bool = False,
    date_format: str | None = None,
    empty_values: tuple[str, ...] = (),
) -> Column:
    """A column for run_checks, which never looks at meanings, so every one is `other`."""
    return Column(name, Meaning.OTHER, type_, not required, id_, date_format, empty_values)


def rows(*values: Values, source_file: str = "test.csv") -> list[RawRow]:
    return [RawRow(RowRef(source_file, n, n), values[n - 1]) for n in range(1, len(values) + 1)]


def run(
    columns: Sequence[Column], raw_rows: Sequence[RawRow]
) -> tuple[dict[tuple[CN, str | None], CheckResult], list[Failure]]:
    failures: list[Failure] = []
    results = run_checks(columns, raw_rows, failures.append)
    return {(result.check, result.column): result for result in results}, failures


def check(columns: Sequence[Column], raw_rows: Sequence[RawRow], name: CN, column: str | None) -> CheckResult:
    return run(columns, raw_rows)[0][(name, column)]


def counts(result: CheckResult) -> tuple[bool, int, int]:
    return result.passed, result.checked, result.failed


# -- which checks, in what order --------------------------------------------------------------------------------


def test_each_column_gets_its_checks_in_order_then_the_table_checks() -> None:
    columns = [
        col("Roll_No", required=True, id_=True),
        col("Marks", ColumnType.INTEGER),
        col("Fee", ColumnType.DECIMAL, required=True),
        col("DOB", ColumnType.DATE, date_format="DD/MM/YYYY"),
        col("Joined", ColumnType.DATE, date_format="YYYY-MM-DD"),
        col("Exam", ColumnType.DATE, date_format="DD-Mon-YYYY"),
        col("Present", ColumnType.BOOLEAN, required=True),
    ]

    results = run_checks(columns, rows({"Roll_No": "1"}), lambda failure: None)

    assert [(r.check, r.column) for r in results] == [
        (CN.COLUMN_EXISTS, "Roll_No"),
        (CN.NOT_EMPTY, "Roll_No"),
        (CN.COLUMN_EXISTS, "Marks"),
        (CN.TYPE_CAST, "Marks"),
        (CN.LEADING_ZEROS, "Marks"),
        (CN.COLUMN_EXISTS, "Fee"),
        (CN.TYPE_CAST, "Fee"),
        (CN.LEADING_ZEROS, "Fee"),
        (CN.NOT_EMPTY, "Fee"),
        (CN.COLUMN_EXISTS, "DOB"),
        (CN.TYPE_CAST, "DOB"),
        (CN.DATE_AMBIGUOUS, "DOB"),
        (CN.COLUMN_EXISTS, "Joined"),
        (CN.TYPE_CAST, "Joined"),
        (CN.COLUMN_EXISTS, "Exam"),
        (CN.TYPE_CAST, "Exam"),
        (CN.COLUMN_EXISTS, "Present"),
        (CN.TYPE_CAST, "Present"),
        (CN.NOT_EMPTY, "Present"),
        (CN.ID_PRESENT, None),
        (CN.ID_NOT_EMPTY, None),
        (CN.ID_UNIQUE, None),
    ]


@pytest.mark.parametrize("date_format", ["DD/MM/YYYY", "MM/DD/YYYY", "DD-MM-YYYY", "MM-DD-YYYY"])
def test_date_ambiguous_runs_for_each_format_with_two_digit_day_and_month(date_format: str) -> None:
    results, _ = run([col("D", ColumnType.DATE, date_format=date_format)], rows({"D": "x"}))

    assert (CN.DATE_AMBIGUOUS, "D") in results


def test_without_an_id_column_id_present_fails_and_the_other_id_checks_are_not_reported() -> None:
    results = run_checks([col("Name")], rows({"Name": "A"}), lambda failure: None)

    assert [(r.check, counts(r)) for r in results if r.column is None] == [(CN.ID_PRESENT, (False, 1, 1))]


def test_every_check_has_a_pass_rule() -> None:
    assert set(PASSES) == set(CheckName)


# -- column_exists ----------------------------------------------------------------------------------------------


def test_column_exists_passes_when_one_row_has_the_key() -> None:
    result = check([col("House")], rows({}, {}, {"House": "Red"}), CN.COLUMN_EXISTS, "House")

    assert counts(result) == (True, 1, 0)


def test_column_exists_counts_a_key_holding_json_null() -> None:
    """The key is in row_data (`row_data ? key`), so the column exists; its value is still empty (A20)."""
    results, _ = run([col("House", required=True)], rows({"House": None}))

    assert counts(results[(CN.COLUMN_EXISTS, "House")]) == (True, 1, 0)
    assert counts(results[(CN.NOT_EMPTY, "House")]) == (False, 1, 1)


def test_column_exists_fails_when_no_row_has_the_key_and_records_no_row() -> None:
    results, failures = run([col("House")], rows({"Name": "A"}, {"Name": "B"}))

    assert counts(results[(CN.COLUMN_EXISTS, "House")]) == (False, 1, 1)
    assert results[(CN.COLUMN_EXISTS, "House")].sample_rows == ()
    assert [f for f in failures if f.check is CN.COLUMN_EXISTS] == []


# -- type_cast --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("failed", "checked", "passes"),
    [(1, 1000, True), (2, 2000, True), (2, 1000, False), (3, 2999, False), (1, 999, False), (0, 0, True), (0, 5, True)],
)
def test_type_cast_passes_with_at_most_one_failure_in_a_thousand(failed: int, checked: int, passes: bool) -> None:
    values = [{"Marks": "x"}] * failed + [{"Marks": "7"}] * (checked - failed)

    result = check([col("Marks", ColumnType.INTEGER)], rows(*values), CN.TYPE_CAST, "Marks")

    assert counts(result) == (passes, checked, failed)
    assert result.failure_rate == (failed / checked if checked else 0.0)


@pytest.mark.parametrize(
    ("failed", "checked", "passes"),
    [
        (1, 1000, True),
        (2, 2000, True),
        (125, 250_000, True),
        (250, 250_000, True),
        (251, 250_000, False),
        (2, 1000, False),
        (3, 2999, False),
        (160, 20_000, False),
        (0, 0, True),
        (10**12, 10**15, True),
        (10**12 + 1, 10**15, False),
    ],
)
def test_the_threshold_is_exact_in_integers(failed: int, checked: int, passes: bool) -> None:
    assert at_most_one_in_a_thousand(checked, failed) is passes


def test_type_cast_counts_only_non_empty_values() -> None:
    values: list[Values] = [{}, {"Marks": None}, {"Marks": ""}, {"Marks": " \t"}, {"Marks": "AB"}, {"Marks": "12"}]
    values.append({"Marks": "x"})

    result = check([col("Marks", ColumnType.INTEGER, empty_values=("AB",))], rows(*values), CN.TYPE_CAST, "Marks")

    assert counts(result) == (False, 2, 1)
    assert [r.source_row for r in result.sample_rows] == [7]


def test_a_listed_empty_value_is_no_cast_failure_but_fails_not_empty_when_the_column_is_required() -> None:
    marks = col("Marks", ColumnType.INTEGER, required=True, empty_values=("AB",))

    results, _ = run([marks], rows({"Marks": "AB"}, {"Marks": "56"}))

    assert counts(results[(CN.TYPE_CAST, "Marks")]) == (True, 1, 0)
    assert counts(results[(CN.NOT_EMPTY, "Marks")]) == (False, 2, 1)


def test_empty_values_match_exactly_after_trimming() -> None:
    """A20: " AB " is "AB" once trimmed, so it is empty; "ab" is not "AB", so it must convert, and cannot."""
    marks = col("Marks", ColumnType.INTEGER, empty_values=("AB",))

    result = check([marks], rows({"Marks": " AB\t"}, {"Marks": "ab"}), CN.TYPE_CAST, "Marks")

    assert counts(result) == (False, 1, 1)
    assert [r.source_row for r in result.sample_rows] == [2]


def test_a_passing_check_still_lists_its_failures() -> None:
    """A5: the one bad date in a thousand passes type_cast, and a person can still find it."""
    values = [{"Date": "16/06/2026"}] * 999 + [{"Date": "2026-06-16"}]

    result = check([col("Date", ColumnType.DATE, date_format="DD/MM/YYYY")], rows(*values), CN.TYPE_CAST, "Date")

    assert counts(result) == (True, 1000, 1)
    assert [r.source_row for r in result.sample_rows] == [1000]


# -- leading_zeros ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "flagged"),
    [
        ("000123", True),
        ("07.5", True),
        ("00", True),
        ("-01", True),
        ("+007", True),
        (" 007 ", True),  # trimmed first
        ("0123abc", True),  # whether or not it converts (A4)
        ("0", False),
        ("0.5", False),
        ("-0", False),
        ("10", False),
        ("0x", False),
        (".05", False),
    ],
)
def test_leading_zeros_flags_a_zero_followed_by_a_digit(value: str, flagged: bool) -> None:
    result = check([col("Roll_No", ColumnType.DECIMAL)], rows({"Roll_No": value}), CN.LEADING_ZEROS, "Roll_No")

    assert counts(result) == (not flagged, 1, int(flagged))


def test_leading_zeros_counts_non_empty_values() -> None:
    values = [{"Roll_No": "000417"}, {"Roll_No": ""}, {}, {"Roll_No": "418"}]

    result = check([col("Roll_No", ColumnType.INTEGER)], rows(*values), CN.LEADING_ZEROS, "Roll_No")

    assert counts(result) == (False, 2, 1)


# -- date_ambiguous ---------------------------------------------------------------------------------------------

DD_MM = col("Exam_Date", ColumnType.DATE, date_format="DD/MM/YYYY")


def test_date_ambiguous_fails_when_every_checked_value_reads_both_ways() -> None:
    values = [{"Exam_Date": f"{day:02d}/07/2026"} for day in range(6, 12)]

    result = check([DD_MM], rows(*values), CN.DATE_AMBIGUOUS, "Exam_Date")

    assert counts(result) == (False, 6, 6)


def test_one_day_above_12_settles_the_order_for_the_column() -> None:
    values = [{"Exam_Date": "06/07/2026"}, {"Exam_Date": "07/07/2026"}, {"Exam_Date": "13/07/2026"}]

    result = check([DD_MM], rows(*values), CN.DATE_AMBIGUOUS, "Exam_Date")

    assert counts(result) == (True, 3, 2)
    assert [r.source_row for r in result.sample_rows] == [1, 2]


def test_date_ambiguous_looks_only_at_values_that_convert() -> None:
    values = [{"Exam_Date": "05/07/2026"}, {"Exam_Date": "2026-07-05"}, {"Exam_Date": "31/02/2026"}, {"Exam_Date": ""}]

    results, _ = run([DD_MM], rows(*values))

    assert counts(results[(CN.DATE_AMBIGUOUS, "Exam_Date")]) == (False, 1, 1)
    assert counts(results[(CN.TYPE_CAST, "Exam_Date")]) == (False, 3, 2)


def test_a_day_equal_to_the_month_counts_as_ambiguous() -> None:
    """A6: 05/05/2026 is valid both ways round."""
    result = check([DD_MM], rows({"Exam_Date": "05/05/2026"}), CN.DATE_AMBIGUOUS, "Exam_Date")

    assert counts(result) == (False, 1, 1)


def test_date_ambiguous_with_nothing_to_check_passes() -> None:
    result = check([DD_MM], rows({"Exam_Date": "not a date"}), CN.DATE_AMBIGUOUS, "Exam_Date")

    assert counts(result) == (True, 0, 0)
    assert result.failure_rate == 0.0


@pytest.mark.parametrize(
    ("checked", "failed", "passes"), [(0, 0, True), (1, 1, False), (8640, 8640, False), (2, 1, True)]
)
def test_the_ambiguity_rule(checked: int, failed: int, passes: bool) -> None:
    assert not_all_ambiguous(checked, failed) is passes


def test_month_first_formats_swap_the_other_way() -> None:
    mm_dd = col("D", ColumnType.DATE, date_format="MM-DD-YYYY")

    result = check([mm_dd], rows({"D": "07-13-2026"}, {"D": "07-05-2026"}), CN.DATE_AMBIGUOUS, "D")

    assert counts(result) == (True, 2, 1)
    assert [r.source_row for r in result.sample_rows] == [2]


def test_a_failing_date_ambiguous_stores_every_ambiguous_value_after_the_last_row() -> None:
    """A34: when nothing settles the order, every ambiguous date is a problem, and is stored."""
    columns = [DD_MM, col("Marks", ColumnType.INTEGER)]
    values = [{"Exam_Date": "06/07/2026", "Marks": "x"}, {"Exam_Date": "31/02/2026"}, {"Exam_Date": "07/07/2026"}]

    results, failures = run(columns, rows(*values))

    assert counts(results[(CN.DATE_AMBIGUOUS, "Exam_Date")]) == (False, 2, 2)
    assert [(f.check, f.ref.source_row, f.value) for f in failures] == [
        (CN.TYPE_CAST, 1, "x"),
        (CN.TYPE_CAST, 2, "31/02/2026"),
        (CN.DATE_AMBIGUOUS, 1, "06/07/2026"),  # held to the end, then sent in row order
        (CN.DATE_AMBIGUOUS, 3, "07/07/2026"),
    ]


def test_a_passing_date_ambiguous_stores_nothing_but_keeps_its_counts() -> None:
    """A34: one date that settles the order makes every ambiguous date harmless, before or after it. The 125
    unconvertible dates of GV attendance are a different matter: type_cast stores them although it passes."""
    values = [{"Exam_Date": "06/07/2026"}, {"Exam_Date": "13/07/2026"}, {"Exam_Date": "08/07/2026"}]

    results, failures = run([DD_MM], rows(*values))

    result = results[(CN.DATE_AMBIGUOUS, "Exam_Date")]
    assert counts(result) == (True, 3, 2)
    assert [r.source_row for r in result.sample_rows] == [1, 3]
    assert [f for f in failures if f.check is CN.DATE_AMBIGUOUS] == []


@given(st.lists(st.dates(), max_size=12))
def test_ambiguous_values_are_stored_exactly_when_the_check_fails(days: list[date]) -> None:
    values = [{"Exam_Date": f"{day.day:02d}/{day.month:02d}/{day.year:04d}"} for day in days]

    results, failures = run([DD_MM], rows(*values))

    stored = [f.ref.source_row for f in failures if f.check is CN.DATE_AMBIGUOUS]
    result = results[(CN.DATE_AMBIGUOUS, "Exam_Date")]
    assert result.failed == sum(day.day <= 12 for day in days)
    assert stored == ([] if result.passed else list(range(1, len(days) + 1)))


@given(st.dates())
def test_a_value_is_ambiguous_exactly_when_its_day_is_at_most_12(day: date) -> None:
    value = f"{day.day:02d}/{day.month:02d}/{day.year:04d}"

    result = check([DD_MM], rows({"Exam_Date": value}), CN.DATE_AMBIGUOUS, "Exam_Date")

    assert result.failed == (1 if day.day <= 12 else 0)


# -- not_empty --------------------------------------------------------------------------------------------------


def test_not_empty_counts_every_kind_of_empty_over_all_rows() -> None:
    values: list[Values] = [{}, {"Score": None}, {"Score": ""}, {"Score": "  "}, {"Score": "AB"}, {"Score": "78"}]
    score = col("Score", ColumnType.INTEGER, required=True, empty_values=("AB",))

    result = check([score], rows(*values), CN.NOT_EMPTY, "Score")

    assert counts(result) == (False, 6, 5)


def test_not_empty_passes_when_every_value_is_there() -> None:
    result = check([col("Name", required=True)], rows({"Name": "A"}, {"Name": "B"}), CN.NOT_EMPTY, "Name")

    assert counts(result) == (True, 2, 0)


def test_a_column_that_may_be_empty_has_no_not_empty_check() -> None:
    results, _ = run([col("Remarks")], rows({"Remarks": ""}))

    assert (CN.NOT_EMPTY, "Remarks") not in results


# -- id_present, id_not_empty, id_unique ------------------------------------------------------------------------

ROLL, SECTION = col("Roll_No", required=True, id_=True), col("Section", required=True, id_=True)


def test_id_present_passes_with_one_id_column() -> None:
    assert counts(check([ROLL], rows({"Roll_No": "1"}), CN.ID_PRESENT, None)) == (True, 1, 0)


def test_id_not_empty_fails_a_row_with_one_empty_part_and_records_its_parts() -> None:
    results, failures = run(
        [ROLL, SECTION], rows({"Roll_No": "1", "Section": "A"}, {"Roll_No": " 2 ", "Section": "\t"})
    )

    assert counts(results[(CN.ID_NOT_EMPTY, None)]) == (False, 2, 1)
    (failure,) = [f for f in failures if f.check is CN.ID_NOT_EMPTY]
    assert (failure.ref.source_row, failure.value) == (2, json.dumps([" 2 ", "\t"]))


def test_an_empty_id_part_also_fails_when_the_column_may_be_empty() -> None:
    """A20: can_be_empty on an ID column does not excuse an empty ID part."""
    roll = col("Roll_No", id_=True)

    result = check([roll], rows({"Roll_No": "1"}, {}), CN.ID_NOT_EMPTY, None)

    assert counts(result) == (False, 2, 1)


def test_id_unique_counts_each_row_that_repeats_an_earlier_row() -> None:
    results, failures = run([ROLL], rows({"Roll_No": "7"}, {"Roll_No": "7"}, {"Roll_No": "7"}))

    assert counts(results[(CN.ID_UNIQUE, None)]) == (False, 3, 2)
    assert [r.source_row for r in results[(CN.ID_UNIQUE, None)].sample_rows] == [2, 3]
    assert [f.value for f in failures if f.check is CN.ID_UNIQUE] == ['["7"]', '["7"]']


def test_id_unique_leaves_out_rows_with_an_empty_id_part() -> None:
    values = [{"Roll_No": "1", "Section": "A"}, {"Roll_No": "1"}, {"Roll_No": "1", "Section": ""}]

    results, _ = run([ROLL, SECTION], rows(*values))

    assert counts(results[(CN.ID_UNIQUE, None)]) == (True, 1, 0)
    assert counts(results[(CN.ID_NOT_EMPTY, None)]) == (False, 3, 2)


def test_id_unique_compares_trimmed_text() -> None:
    """A3: " 7\t" and "7" are the same ID; "007" and "7" are not, although they are the same integer."""
    values = [{"Roll_No": "7"}, {"Roll_No": " 7\t"}, {"Roll_No": "007"}]

    result = check([col("Roll_No", ColumnType.INTEGER, required=True, id_=True)], rows(*values), CN.ID_UNIQUE, None)

    assert counts(result) == (False, 3, 1)
    assert [r.source_row for r in result.sample_rows] == [2]


def test_id_unique_compares_every_part_of_the_id() -> None:
    values = [
        {"Roll_No": "417", "Section": "A"},
        {"Roll_No": "417", "Section": "C"},
        {"Roll_No": "417", "Section": "A"},
    ]

    result = check([ROLL, SECTION], rows(*values), CN.ID_UNIQUE, None)

    assert counts(result) == (False, 3, 1)
    assert [r.source_row for r in result.sample_rows] == [3]


# -- sample rows, failures, order -------------------------------------------------------------------------------


def test_sample_rows_are_the_ten_lowest_failing_rows_in_c_order() -> None:
    upper = rows(*[{"Marks": "x"}] * 8, source_file="B.csv")
    lower = rows(*[{"Marks": "x"}] * 8, source_file="a.csv")
    raw = [RawRow(RowRef(r.ref.source_file, r.ref.source_row, i), r.values) for i, r in enumerate(upper + lower, 1)]

    result = check([col("Marks", ColumnType.INTEGER)], raw, CN.TYPE_CAST, "Marks")

    assert result.failed == 16
    assert len(result.sample_rows) == SAMPLE_SIZE
    assert [(r.source_file, r.source_row) for r in result.sample_rows] == [("B.csv", n) for n in range(1, 9)] + [
        ("a.csv", 1),
        ("a.csv", 2),
    ]


def test_every_failing_value_goes_to_the_sink_as_received() -> None:
    columns = [col("Roll_No", ColumnType.INTEGER, required=True, id_=True), col("Marks", ColumnType.INTEGER)]
    values = [{"Roll_No": "001", "Marks": " x "}, {"Roll_No": "001", "Marks": "5"}, {"Marks": "y"}]

    failures: list[Failure] = []

    results = run_checks(columns, rows(*values), failures.append)

    for index, result in enumerate(results):
        sent = [f for f in failures if f.check_index == index]
        assert all((f.check, f.column) == (result.check, result.column) for f in sent)
        if result.check not in (CN.COLUMN_EXISTS, CN.ID_PRESENT):
            assert len(sent) == result.failed
            assert tuple(f.ref for f in sent)[:SAMPLE_SIZE] == result.sample_rows
    assert [(f.check, f.ref.source_row, f.value) for f in failures] == [
        (CN.LEADING_ZEROS, 1, "001"),
        (CN.TYPE_CAST, 1, " x "),
        (CN.LEADING_ZEROS, 2, "001"),
        (CN.ID_UNIQUE, 2, '["001"]'),
        (CN.NOT_EMPTY, 3, None),
        (CN.TYPE_CAST, 3, "y"),
        (CN.ID_NOT_EMPTY, 3, "[null]"),  # row by row; within a row, column by column, then the ID
    ]


def test_the_checks_read_the_rows_once_as_they_stream() -> None:
    read = []

    def stream() -> Iterator[RawRow]:
        for row in rows({"Name": "A"}, {"Name": "B"}):
            read.append(row.ref.source_row)
            yield row

    results = run_checks([col("Name", required=True)], stream(), lambda failure: None)

    assert read == [1, 2]
    assert results[1].checked == 2


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param(RowRef("a.csv", 1, 1), RowRef("a.csv", 1, 1), id="the same row twice"),
        pytest.param(RowRef("a.csv", 2, 2), RowRef("a.csv", 1, 3), id="source_row goes down"),
        pytest.param(RowRef("a.csv", 1, 5), RowRef("a.csv", 1, 4), id="raw id goes down within a row"),
        pytest.param(RowRef("a.csv", 1, 1), RowRef("B.csv", 1, 2), id="B comes before a in C order"),
    ],
)
def test_rows_out_of_order_raise(first: RowRef, second: RowRef) -> None:
    with pytest.raises(RowOrderError, match="must arrive in"):
        run_checks([col("Name")], [RawRow(first, {}), RawRow(second, {})], lambda failure: None)


def test_a_repeated_source_row_is_fine_when_the_raw_id_goes_up() -> None:
    """Decision 4: (source_file, source_row) is not unique in raw_records; raw_id breaks the tie."""
    raw = [RawRow(RowRef("test.csv", 1, 10), {"Roll_No": "1"}), RawRow(RowRef("test.csv", 1, 11), {"Roll_No": "1"})]

    result = check([ROLL], raw, CN.ID_UNIQUE, None)

    assert counts(result) == (False, 2, 1)
    assert result.sample_rows == (RowRef("test.csv", 1, 11),)


def test_no_rows_at_all() -> None:
    results, failures = run([ROLL, col("Marks", ColumnType.INTEGER)], [])

    assert counts(results[(CN.COLUMN_EXISTS, "Roll_No")]) == (False, 1, 1)
    assert counts(results[(CN.TYPE_CAST, "Marks")]) == (True, 0, 0)
    assert counts(results[(CN.ID_UNIQUE, None)]) == (True, 0, 0)
    assert failures == []


# -- what is stored: at most store_limit values per check (A1, A34) -----------------------------------------------


def run_limited(
    columns: Sequence[Column], raw_rows: Sequence[RawRow], limit: int
) -> tuple[dict[tuple[CN, str | None], CheckResult], list[Failure]]:
    failures: list[Failure] = []
    results = run_checks(columns, raw_rows, failures.append, limit)
    return {(result.check, result.column): result for result in results}, failures


def test_a_check_stores_at_most_the_limit_and_says_it_was_capped() -> None:
    results, failures = run_limited([col("Marks", ColumnType.INTEGER)], rows(*[{"Marks": "x"}] * 5), 3)

    result = results[(CN.TYPE_CAST, "Marks")]
    assert (counts(result), result.stored, result.capped) == ((False, 5, 5), 3, True)  # the counts stay exact
    assert [f.ref.source_row for f in failures] == [1, 2, 3]  # the lowest rows
    assert [r.source_row for r in result.sample_rows] == [1, 2, 3, 4, 5]


def test_a_check_with_exactly_the_limit_is_not_capped() -> None:
    results, failures = run_limited([col("Marks", ColumnType.INTEGER)], rows(*[{"Marks": "x"}] * 3), 3)

    result = results[(CN.TYPE_CAST, "Marks")]
    assert (result.failed, result.stored, result.capped, len(failures)) == (3, 3, False, 3)


def test_not_empty_stores_nothing_for_a_column_that_never_appears() -> None:
    """A34: column_exists already says why every row is empty; storing one value per row would add nothing."""
    results, failures = run_limited([col("House", required=True)], rows({"Name": "A"}, {"Name": "B"}), 10)

    not_empty = results[(CN.NOT_EMPTY, "House")]
    assert counts(results[(CN.COLUMN_EXISTS, "House")]) == (False, 1, 1)
    assert (counts(not_empty), not_empty.stored, not_empty.capped) == ((False, 2, 2), 0, False)
    assert [r.source_row for r in not_empty.sample_rows] == [1, 2]
    assert failures == []


def test_not_empty_stores_the_rows_before_its_column_first_appears() -> None:
    values: list[Values] = [{"Name": "A"}, {"House": ""}, {}, {"House": "Red"}]

    results, failures = run_limited([col("House", required=True)], rows(*values), 10)

    assert [(f.ref.source_row, f.value) for f in failures] == [(1, None), (2, ""), (3, None)]
    assert results[(CN.NOT_EMPTY, "House")].stored == 3


def test_held_ambiguous_dates_obey_the_limit() -> None:
    results, failures = run_limited([DD_MM], rows(*[{"Exam_Date": "06/07/2026"}] * 5), 2)

    result = results[(CN.DATE_AMBIGUOUS, "Exam_Date")]
    assert (counts(result), result.stored, result.capped) == ((False, 5, 5), 2, True)
    assert [f.ref.source_row for f in failures] == [1, 2]


def test_a_settled_date_ambiguous_stores_nothing_and_is_not_capped() -> None:
    values = [{"Exam_Date": "06/07/2026"}] * 5 + [{"Exam_Date": "13/07/2026"}]

    results, failures = run_limited([DD_MM], rows(*values), 2)

    result = results[(CN.DATE_AMBIGUOUS, "Exam_Date")]
    assert (counts(result), result.stored, result.capped) == ((True, 6, 5), 0, False)
    assert failures == []


@given(st.lists(st.sampled_from(["x", "07", "7", "", None]), max_size=30), st.integers(min_value=0, max_value=6))
def test_a_limited_run_stores_the_first_values_an_unlimited_run_stores(values: list[str | None], limit: int) -> None:
    """None is a row without the key. Whatever the limit, each check stores the first `limit` values it would store
    without one, in the same order, says it was capped exactly when it would have stored more, and counts the same."""
    raw = rows(*[{} if value is None else {"Marks": value} for value in values])
    columns = [col("Marks", ColumnType.INTEGER, required=True)]

    everything, all_failures = run_limited(columns, raw, 10**9)
    limited, failures = run_limited(columns, raw, limit)

    assert list(limited.values()) == list(everything.values())
    for key, result in limited.items():
        unlimited = [f for f in all_failures if (f.check, f.column) == key]
        assert [f for f in failures if (f.check, f.column) == key] == unlimited[:limit]
        assert (result.stored, result.capped) == (min(len(unlimited), limit), len(unlimited) > limit)


def test_many_absent_required_columns_store_nothing_and_hold_nothing() -> None:
    """Fifteen required columns that no row has: each fails not_empty on every row, and none is stored or held."""
    absent = [col(f"Absent_{n}", required=True) for n in range(15)]
    columns = [col("Roll_No", required=True, id_=True), col("Marks", ColumnType.INTEGER), *absent]
    values = [{"Roll_No": f"{n:06d}", "Marks": "x" if n % 2 else "7"} for n in range(20_000)]
    held: list[int] = []

    def sink(failure: Failure) -> None:
        held.append(failure.check_index)

    results = run_checks(columns, rows(*values), sink, 100)

    by_check = {(r.check, r.column): r for r in results}
    assert all(by_check[(CN.NOT_EMPTY, c.source_name)].failed == 20_000 for c in absent)
    assert all(by_check[(CN.NOT_EMPTY, c.source_name)].stored == 0 for c in absent)
    type_cast = by_check[(CN.TYPE_CAST, "Marks")]
    assert (type_cast.failed, type_cast.stored, type_cast.capped) == (10_000, 100, True)
    assert len(held) == 100
