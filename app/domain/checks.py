"""The eight checks of a suggestion (openapi.yaml CheckResult), run in ONE pass over the dataset's raw rows.

run_checks takes the rows sorted by (source_file in C order, source_row, raw id) (decision 4). It verifies that order
as the rows arrive and raises RowOrderError when it breaks, because two results depend on it: sample_rows lists the
lowest failing rows first, and id_unique counts the rows that repeat an EARLIER row.

Every failing value goes to the failure sink as soon as it is found (A1), so the service can stream it into
check_failures with COPY instead of holding it. Memory therefore stays bounded however many rows there are: counters,
and at most SAMPLE_SIZE rows per check. The one exception is the set of IDs seen so far (see _IdChecks).

date_ambiguous is the one check whose values are stored only when the check fails (A34): a value is stored when it is
a problem in itself, and one ambiguous date is a problem only when nothing in the data settles the day/month order.
So it holds its ambiguous values until a date settles the order, then drops them and holds nothing more, or until the
rows end with the check failing, and then sends them all. Its counts are the same either way.

How each check decides is in PASSES; what each one counts is in _ColumnChecks.observe and _IdChecks.observe.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, TypeAlias

from app.domain.casting import SWAPPABLE_FORMATS, ColumnType, Rule, non_empty, rule_for, swapped_is_real
from app.domain.design import Column

SAMPLE_SIZE: Final = 10
"""openapi.yaml: "sample_rows: up to 10 failing rows ... lowest first"."""

LEADING_ZERO: Final = re.compile("^[+-]?0[0-9]")
"""leading_zeros: "a leading zero followed by a digit (000123, 07.5; not 0 or 0.5)", at the start of the trimmed value,
whether or not the value converts (A4)."""


class CheckName(StrEnum):
    """openapi.yaml CheckResult.check, in the order the results list them."""

    COLUMN_EXISTS = "column_exists"
    TYPE_CAST = "type_cast"
    LEADING_ZEROS = "leading_zeros"
    DATE_AMBIGUOUS = "date_ambiguous"
    NOT_EMPTY = "not_empty"
    ID_PRESENT = "id_present"
    ID_NOT_EMPTY = "id_not_empty"
    ID_UNIQUE = "id_unique"


@dataclass(frozen=True, slots=True, order=True)
class RowRef:
    """Where a raw row came from, ordered the way the checks need it (decision 4).

    Python compares strings by code point, which is the order of PostgreSQL's "C" collation over UTF-8. raw_id breaks
    ties, since (source_file, source_row) is not unique in raw_records.
    """

    source_file: str
    source_row: int
    raw_id: int


@dataclass(frozen=True, slots=True)
class RawRow:
    """One raw_records row, as the checks see it.

    `values` maps each source column of the design that is PRESENT in row_data (`row_data ? key`) to its text
    (`row_data ->> key`), which is None for a JSON null (decision 5). A key missing from `values` is missing from the
    row. Either way the value is empty; only column_exists tells the two apart.
    """

    ref: RowRef
    values: Mapping[str, str | None]


@dataclass(frozen=True, slots=True)
class Failure:
    """One failing value, as check_failures stores it (A1).

    `check_index` is the result's position in the list run_checks returns. `value` is the raw value as received,
    untrimmed, or None when it is missing. For id_not_empty it is the row's ID values as a JSON array (null where one is
    missing); for id_unique, the trimmed ID that repeats, as a JSON array. column_exists and id_present fail for the
    whole table, not for a row, so they send no Failure.
    """

    check_index: int
    check: CheckName
    column: str | None
    ref: RowRef
    value: str | None


FailureSink: TypeAlias = Callable[[Failure], None]


@dataclass(frozen=True, slots=True)
class CheckResult:
    """openapi.yaml CheckResult. sample_rows keeps raw_id too; the API shows only source_file and source_row."""

    check: CheckName
    column: str | None
    passed: bool
    checked: int
    failed: int
    sample_rows: tuple[RowRef, ...]

    @property
    def failure_rate(self) -> float:
        """openapi.yaml: "failure_rate = failed / checked"; 0.0 when nothing was checked (decision 3)."""
        return self.failed / self.checked if self.checked else 0.0


class RowOrderError(ValueError):
    """The rows did not arrive sorted by (source_file, source_row, raw id): a bug in the query that reads them."""

    def __init__(self, previous: RowRef, current: RowRef) -> None:
        super().__init__(
            f"rows must arrive in (source_file, source_row, raw_id) order: {current} came after {previous}"
        )


# -- how each check decides -------------------------------------------------------------------------------------


def no_failures(checked: int, failed: int) -> bool:
    """column_exists, leading_zeros, not_empty, id_present, id_not_empty and id_unique: pass if failed = 0."""
    return failed == 0


def at_most_one_in_a_thousand(checked: int, failed: int) -> bool:
    """type_cast: "passes if failure_rate <= 0.001". Compared in integers, so no float rounding can move the edge
    (decision 3): failed / checked <= 1/1000 exactly when failed * 1000 <= checked. 1 of 1,000 and 2 of 2,000 pass;
    2 of 1,000 and 3 of 2,999 fail; nothing checked passes."""
    return failed * 1000 <= checked


def not_all_ambiguous(checked: int, failed: int) -> bool:
    """date_ambiguous: "Fails if checked > 0 and every checked value is ambiguous: nothing in the data shows which order
    is right." One value whose day is above 12 settles the order for the whole column."""
    return not (checked > 0 and failed == checked)


PASSES: Final[Mapping[CheckName, Callable[[int, int], bool]]] = {
    CheckName.COLUMN_EXISTS: no_failures,
    CheckName.TYPE_CAST: at_most_one_in_a_thousand,
    CheckName.LEADING_ZEROS: no_failures,
    CheckName.DATE_AMBIGUOUS: not_all_ambiguous,
    CheckName.NOT_EMPTY: no_failures,
    CheckName.ID_PRESENT: no_failures,
    CheckName.ID_NOT_EMPTY: no_failures,
    CheckName.ID_UNIQUE: no_failures,
}


# -- counting ---------------------------------------------------------------------------------------------------


class _Tally:
    """The running count of one check: what it looked at, what failed, and the first SAMPLE_SIZE failing rows."""

    __slots__ = ("check", "checked", "column", "failed", "index", "samples", "sink")

    def __init__(self, check: CheckName, column: str | None, index: int, sink: FailureSink) -> None:
        self.check = check
        self.column = column
        self.index = index
        self.sink = sink
        self.checked = 0
        self.failed = 0
        self.samples: list[RowRef] = []

    def fail(self, ref: RowRef, value: str | None) -> None:
        self.failed += 1
        if len(self.samples) < SAMPLE_SIZE:  # rows arrive in order, so the first ten are the lowest ten
            self.samples.append(ref)
        self.sink(Failure(self.index, self.check, self.column, ref, value))

    def result(self) -> CheckResult:
        passed = PASSES[self.check](self.checked, self.failed)
        return CheckResult(self.check, self.column, passed, self.checked, self.failed, tuple(self.samples))


class _HeldTally(_Tally):
    """date_ambiguous's tally: it counts like any other, but keeps its failures back from the sink (A34).

    settle() says a checked value was not ambiguous, so the check can no longer fail: the held failures are dropped,
    and later ones are counted without being kept. release() sends what is held if the check failed."""

    __slots__ = ("held",)

    def __init__(self, check: CheckName, column: str | None, index: int, sink: FailureSink) -> None:
        super().__init__(check, column, index, sink)
        self.held: list[Failure] | None = []

    def fail(self, ref: RowRef, value: str | None) -> None:
        self.failed += 1
        if len(self.samples) < SAMPLE_SIZE:
            self.samples.append(ref)
        if self.held is not None:
            self.held.append(Failure(self.index, self.check, self.column, ref, value))

    def settle(self) -> None:
        self.held = None

    def release(self) -> None:
        if self.held is not None and not self.result().passed:
            for failure in self.held:
                self.sink(failure)
        self.held = None


class _Tallies:
    """Creates the tallies in result order, numbering them: the number is a failure's check_index."""

    def __init__(self, sink: FailureSink) -> None:
        self.sink = sink
        self.all: list[_Tally] = []

    def new(self, check: CheckName, column: str | None) -> _Tally:
        tally = _Tally(check, column, len(self.all), self.sink)
        self.all.append(tally)
        return tally

    def new_held(self, check: CheckName, column: str | None) -> _HeldTally:
        tally = _HeldTally(check, column, len(self.all), self.sink)
        self.all.append(tally)
        return tally


class _ColumnChecks:
    """The checks of one column, created in openapi.yaml's order: column_exists always; type_cast unless the type is
    text; leading_zeros for integer and decimal; date_ambiguous for a date in DD/MM/YYYY, MM/DD/YYYY, DD-MM-YYYY or
    MM-DD-YYYY; not_empty when can_be_empty is false."""

    def __init__(self, column: Column, tallies: _Tallies) -> None:
        name = self.name = column.source_name
        self.empty_values = frozenset(column.empty_values)
        self.seen = False
        self.non_empty = 0
        self.exists = tallies.new(CheckName.COLUMN_EXISTS, name)
        rule = rule_for(column.type, column.format)
        self.typed: tuple[Rule, _Tally] | None = (
            None if rule is None else (rule, tallies.new(CheckName.TYPE_CAST, name))
        )
        numeric = column.type in (ColumnType.INTEGER, ColumnType.DECIMAL)
        self.leading_zeros = tallies.new(CheckName.LEADING_ZEROS, name) if numeric else None
        swappable = column.type is ColumnType.DATE and column.format in SWAPPABLE_FORMATS
        self.date_ambiguous = tallies.new_held(CheckName.DATE_AMBIGUOUS, name) if swappable else None
        self.not_empty = None if column.can_be_empty else tallies.new(CheckName.NOT_EMPTY, name)

    def observe(self, ref: RowRef, values: Mapping[str, str | None]) -> str | None:
        """Count one row; return its trimmed value, or None when the value is empty."""
        if not self.seen and self.name in values:
            self.seen = True
        raw = values.get(self.name)
        trimmed = non_empty(raw, self.empty_values)
        if trimmed is None:
            if self.not_empty is not None:  # not_empty: "empty values; passes if failed = 0. checked = rows."
                self.not_empty.fail(ref, raw)
            return None
        self.non_empty += 1
        if self.typed is not None:  # type_cast: "non-empty values that fail to convert ... checked = non-empty values"
            rule, type_cast = self.typed
            match = rule.regex.fullmatch(trimmed)
            if match is None or rule.convert(match) is None:
                type_cast.fail(ref, raw)
            elif self.date_ambiguous is not None:  # date_ambiguous: "looks only at values that convert ... (checked)"
                self.date_ambiguous.checked += 1
                if swapped_is_real(match, rule.parts):
                    self.date_ambiguous.fail(ref, raw)
                else:  # this date settles the order: the check passes, so no ambiguous value is a problem (A34)
                    self.date_ambiguous.settle()
        if self.leading_zeros is not None and LEADING_ZERO.match(trimmed):  # counts non-empty values (A4)
            self.leading_zeros.fail(ref, raw)
        return trimmed

    def finish(self, rows: int) -> None:
        # column_exists: "the source column appears in at least one raw row. checked = 1."
        self.exists.checked, self.exists.failed = 1, 0 if self.seen else 1
        if self.typed is not None:
            self.typed[1].checked = self.non_empty
        if self.leading_zeros is not None:
            self.leading_zeros.checked = self.non_empty
        if self.not_empty is not None:
            self.not_empty.checked = rows
        if self.date_ambiguous is not None:
            self.date_ambiguous.release()


class _IdChecks:
    """id_not_empty and id_unique, which openapi.yaml reports only when at least one column is part of the ID."""

    def __init__(self, columns: Sequence[Column], tallies: _Tallies) -> None:
        self.positions = [index for index, column in enumerate(columns) if column.part_of_id]
        self.names = [columns[index].source_name for index in self.positions]
        self.not_empty = tallies.new(CheckName.ID_NOT_EMPTY, None)
        self.unique = tallies.new(CheckName.ID_UNIQUE, None)
        # The one structure that grows with the data: every full ID seen so far, needed to tell whether a row repeats
        # an EARLIER row. Measured with tracemalloc, a two-part ID such as (Roll_No, Date) costs about 190 bytes a
        # row: a 47 MB peak for GV attendance's 250,000 rows, so some 470 MB at ten times that. Ways out at that
        # scale: keep a 16-byte digest of each ID instead of its strings (83 bytes a row; a collision could hide a
        # repeat, at odds near 1 in 10^26 for 2.5 million IDs), or count the repeats in SQL with row_number() over
        # the ID, which spills to disk instead of filling memory.
        self.seen: set[tuple[str | None, ...]] = set()

    def observe(self, ref: RowRef, trimmed: Sequence[str | None], values: Mapping[str, str | None]) -> None:
        """Count one row, given every column's trimmed value (None when empty) in suggestion order."""
        key = tuple(trimmed[index] for index in self.positions)
        if None in key:  # id_not_empty: "rows where any ID column is empty. checked = rows."
            parts = [values.get(name) for name in self.names]
            self.not_empty.fail(ref, json.dumps(parts, ensure_ascii=False))
            return
        # id_unique: "rows whose ID (all ID columns, trimmed) repeats an earlier row ... Rows with an empty ID value
        # are left out (id_not_empty counts them). checked = rows with a full ID."
        self.unique.checked += 1
        if key in self.seen:
            self.unique.fail(ref, json.dumps(key, ensure_ascii=False))
        else:
            self.seen.add(key)

    def finish(self, rows: int) -> None:
        self.not_empty.checked = rows


def run_checks(columns: Sequence[Column], rows: Iterable[RawRow], failure_sink: FailureSink) -> tuple[CheckResult, ...]:
    """Run every check that applies to the design over the rows, in one pass.

    openapi.yaml: "Checks are listed in suggestion column order (column checks), then the table checks": per column
    [column_exists, type_cast, leading_zeros, date_ambiguous, not_empty], then id_present, id_not_empty, id_unique.
    Each failing value goes to failure_sink as it is found, except date_ambiguous's: those go after the last row, and
    only if that check failed (A34). The rows must be sorted by (source_file, source_row, raw_id); RowOrderError if
    they are not.
    """
    tallies = _Tallies(failure_sink)
    column_checks = [_ColumnChecks(column, tallies) for column in columns]
    id_present = tallies.new(CheckName.ID_PRESENT, None)
    ids = _IdChecks(columns, tallies) if any(column.part_of_id for column in columns) else None
    previous: RowRef | None = None
    count = 0
    for row in rows:
        ref = row.ref
        if previous is not None and not previous < ref:
            raise RowOrderError(previous, ref)
        previous, count = ref, count + 1
        trimmed = [checks.observe(ref, row.values) for checks in column_checks]
        if ids is not None:
            ids.observe(ref, trimmed, row.values)
    for checks in column_checks:
        checks.finish(count)
    # id_present: "at least one column has part_of_id true. checked = 1."
    id_present.checked, id_present.failed = 1, 0 if ids is not None else 1
    if ids is not None:
        ids.finish(count)
    return tuple(tally.result() for tally in tallies.all)
