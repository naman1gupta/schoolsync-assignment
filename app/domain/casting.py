"""Casting raw text into typed values (openapi.yaml "Converting values"; assumption A7).

RULES is the one rule table. Each entry is a type (and, for a date, a format) with a regex string and a converter. The
checks apply it here, in Python. The build's SQL is generated from the same regex strings and limits
(app/db/sqlcast.py), so the two cannot drift apart; tests/unit/test_casting.py pins what every rule accepts and
rejects, and tests/db/test_sqlcast.py proves Python and SQL agree.

The regex strings use only syntax that means the same in Python's `re` and PostgreSQL's ARE: `^` and `$`, bracket
expressions of literal characters such as `[0-9]`, literal characters, groups, `?`, `+`, `{n}` and `|`. Never `\\d` or
`\\s`, which also match Unicode digits and spaces, and no lookarounds, back-references or named groups.

- Python always applies a rule with `re.fullmatch`. Python's `$` also matches just before a final newline, so
  `re.match("^[0-9]+$", "12\\n")` succeeds; PostgreSQL's `$` matches only at the very end.
- A word in any case is spelled out, `[Jj][Aa][Nn]`, never folded. Python's `str.lower()` folds some non-ASCII letters
  into ASCII ones (KELVIN SIGN, U+212A, lowercases to "k"), `re.IGNORECASE` matches LATIN SMALL LETTER LONG S, U+017F,
  as "s", and PostgreSQL's `lower()` depends on the collation. A spelled-out class matches ASCII letters only, in both.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum
from functools import cache
from typing import Final, Literal, TypeAlias

TRIM_CHARS: Final = " \t\n\r\f\v"
"""Exactly what trim() removes: space, tab, newline, carriage return, form feed, vertical tab (decision 2). Not
str.strip()'s default, which also removes U+00A0, U+2003, U+0085, U+001C to U+001F and more; not btrim()'s default,
which removes spaces only."""

BIGINT_MIN: Final = -(2**63)
BIGINT_MAX: Final = 2**63 - 1
BIGINT_MAX_DIGITS: Final = 19
NUMERIC_MAX_INTEGER_DIGITS: Final = 131_072
"""PostgreSQL numeric holds at most this many digits before the point (leading zeros don't count)..."""
NUMERIC_MAX_FRACTION_DIGITS: Final = 16_383
"""...and at most this many after it. A longer value cannot convert, in Python and SQL alike, so nothing can raise
inside a build (A7)."""

TRUE_WORDS: Final = ("y", "yes", "true", "t", "1")
FALSE_WORDS: Final = ("n", "no", "false", "f", "0")
MONTHS: Final = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")

Typed: TypeAlias = int | Decimal | bool | date
"""A converted value. Text has no rule: it always converts, to the trimmed text."""

DatePart: TypeAlias = Literal["day", "month", "year"]
Converter: TypeAlias = Callable[[re.Match[str]], Typed | None]


class ColumnType(StrEnum):
    """openapi.yaml ColumnType."""

    TEXT = "text"
    INTEGER = "integer"
    DECIMAL = "decimal"
    DATE = "date"
    BOOLEAN = "boolean"


RuleKey: TypeAlias = tuple[ColumnType, str | None]
"""(type, format): the format for a date, None for any other type."""


def trim(value: str) -> str:
    """openapi.yaml: "Values are trimmed first." Removes TRIM_CHARS from both ends, and nothing else."""
    return value.strip(TRIM_CHARS)


def non_empty(raw: str | None, empty_values: Collection[str] = ()) -> str | None:
    """The trimmed value, or None when the value is empty.

    openapi.yaml: "Empty" means a value that is "missing from the row, is only whitespace, or (after trimming) equals
    one of the column's empty_values". `raw` is the value as `row_data ->> source_name` gives it: None when the key is
    missing or holds JSON null (A20). empty_values match the trimmed value exactly, case and all (A20).
    """
    if raw is None:
        return None
    trimmed = trim(raw)
    return None if trimmed == "" or trimmed in empty_values else trimmed


def is_empty(raw: str | None, empty_values: Collection[str] = ()) -> bool:
    """Whether a value is empty (see non_empty)."""
    return non_empty(raw, empty_values) is None


ASCII_UPPERCASE: Final = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
ASCII_LOWERCASE: Final = "abcdefghijklmnopqrstuvwxyz"
_ASCII_LOWER: Final = str.maketrans(ASCII_UPPERCASE, ASCII_LOWERCASE)


def ascii_lower(text: str) -> str:
    """Lowercase A to Z and nothing else, unlike str.lower() (see the module docstring). SQL does the same with
    translate(text, ASCII_UPPERCASE, ASCII_LOWERCASE), never lower(), whose result depends on the collation."""
    return text.translate(_ASCII_LOWER)


def any_case(word: str) -> str:
    """A regex matching an ASCII word in any case: "yes" gives "[Yy][Ee][Ss]". Digits stay as they are."""
    return "".join(f"[{char.upper()}{char.lower()}]" if char.isalpha() else char for char in word)


@dataclass(frozen=True, slots=True)
class Rule:
    """One entry of RULES: what a trimmed value must look like, and what it converts to.

    `pattern` is anchored and uses only the shared syntax (module docstring). `convert` takes a value that matched
    and returns its typed value, or None when the shape is right but the value is impossible: beyond a bigint, or the
    31st of April. It never raises. For a date, `parts` says what each of the pattern's three groups holds.
    """

    pattern: str
    convert: Converter
    parts: tuple[DatePart, ...] = ()
    regex: re.Pattern[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "regex", re.compile(self.pattern))

    def cast(self, trimmed: str) -> Typed | None:
        """The typed value of a trimmed value, or None if it cannot convert."""
        match = self.regex.fullmatch(trimmed)
        return None if match is None else self.convert(match)


# -- converters -------------------------------------------------------------------------------------------------


def _to_integer(match: re.Match[str]) -> int | None:
    """openapi.yaml: "optional sign then digits, e.g. -12, 0078. No commas, no decimal point." A7: within a bigint."""
    text = match.group(0)
    digits = text.lstrip("+-").lstrip("0")
    if len(digits) > BIGINT_MAX_DIGITS:  # beyond any bigint; also keeps int() far from its 4,300-digit limit
        return None
    value = -int(digits or "0") if text.startswith("-") else int(digits or "0")
    return value if BIGINT_MIN <= value <= BIGINT_MAX else None


def _to_decimal(match: re.Match[str]) -> Decimal | None:
    """openapi.yaml: "optional sign then digits with an optional fractional part, e.g. 78.5, .5, 100". A7: an exact
    Decimal, never a float, within numeric's limits. "5." does not match the pattern, so it never gets here."""
    text = match.group(0)
    whole, _, fraction = text.lstrip("+-").partition(".")
    if len(whole.lstrip("0")) > NUMERIC_MAX_INTEGER_DIGITS or len(fraction) > NUMERIC_MAX_FRACTION_DIGITS:
        return None
    value = Decimal(text)
    return value.copy_abs() if value.is_zero() else value  # numeric has no negative zero: "-0.0" is 0.0


def _to_boolean(match: re.Match[str]) -> bool:
    """openapi.yaml: "case-insensitive y, yes, true, t, 1 → true; n, no, false, f, 0 → false"."""
    return ascii_lower(match.group(0)) in TRUE_WORDS


def real_date(year: int, month: int, day: int) -> date | None:
    """openapi.yaml: "a real calendar date". None for 31/04, for 29/02 outside leap years and for year 0000 (A7)."""
    try:
        return date(year, month, day)
    except ValueError:
        return None


@cache
def _positions(parts: tuple[DatePart, ...]) -> tuple[int, int, int]:
    """Which regex group holds the year, the month and the day, for a format's parts. Worked out once per format:
    date_fields runs for every date of every row."""
    return parts.index("year"), parts.index("month"), parts.index("day")


def date_fields(match: re.Match[str], parts: tuple[DatePart, ...]) -> tuple[int, int, int]:
    """(year, month, day) as written in a matched date. A month name counts as its number: Jan is 1."""
    groups = match.groups()
    year, month, day = _positions(parts)
    written_month = groups[month]
    month_number = int(written_month) if written_month.isdigit() else MONTHS.index(ascii_lower(written_month)) + 1
    return int(groups[year]), month_number, int(groups[day])


def swapped_is_real(match: re.Match[str], parts: tuple[DatePart, ...]) -> bool:
    """date_ambiguous: "A value is ambiguous if it is also a valid date with day and month swapped". 05/05/2026 is,
    since day and month are equal (A6); 13/05/2026 is not, since there is no month 13."""
    year, month, day = date_fields(match, parts)
    return real_date(year, day, month) is not None


def _date_rule(pattern: str, parts: tuple[DatePart, DatePart, DatePart]) -> Rule:
    """openapi.yaml: a date "must match the column's format exactly and be a real calendar date"."""

    def convert(match: re.Match[str]) -> date | None:
        return real_date(*date_fields(match, parts))

    return Rule(pattern, convert, parts)


# -- the rule table ---------------------------------------------------------------------------------------------

_DAY = _MONTH = "([0-9]{2})"
_YEAR = "([0-9]{4})"
_MONTH_NAME = "(" + "|".join(any_case(month) for month in MONTHS) + ")"
_BOOLEAN = "^(" + "|".join(any_case(word) for word in TRUE_WORDS + FALSE_WORDS) + ")$"

RULES: Final[Mapping[RuleKey, Rule]] = {
    (ColumnType.INTEGER, None): Rule("^[+-]?[0-9]+$", _to_integer),
    (ColumnType.DECIMAL, None): Rule("^[+-]?([0-9]+([.][0-9]+)?|[.][0-9]+)$", _to_decimal),
    (ColumnType.BOOLEAN, None): Rule(_BOOLEAN, _to_boolean),
    (ColumnType.DATE, "DD/MM/YYYY"): _date_rule(f"^{_DAY}/{_MONTH}/{_YEAR}$", ("day", "month", "year")),
    (ColumnType.DATE, "MM/DD/YYYY"): _date_rule(f"^{_MONTH}/{_DAY}/{_YEAR}$", ("month", "day", "year")),
    (ColumnType.DATE, "DD-MM-YYYY"): _date_rule(f"^{_DAY}-{_MONTH}-{_YEAR}$", ("day", "month", "year")),
    (ColumnType.DATE, "MM-DD-YYYY"): _date_rule(f"^{_MONTH}-{_DAY}-{_YEAR}$", ("month", "day", "year")),
    (ColumnType.DATE, "YYYY-MM-DD"): _date_rule(f"^{_YEAR}-{_MONTH}-{_DAY}$", ("year", "month", "day")),
    (ColumnType.DATE, "DD-Mon-YYYY"): _date_rule(f"^{_DAY}-{_MONTH_NAME}-{_YEAR}$", ("day", "month", "year")),
}

DATE_FORMATS: Final[tuple[str, ...]] = tuple(date_format for _, date_format in RULES if date_format is not None)
"""openapi.yaml: "Formats: DD/MM/YYYY, MM/DD/YYYY, DD-MM-YYYY, MM-DD-YYYY, YYYY-MM-DD, DD-Mon-YYYY"."""

SWAPPABLE_FORMATS: Final = frozenset({"DD/MM/YYYY", "MM/DD/YYYY", "DD-MM-YYYY", "MM-DD-YYYY"})
"""The formats date_ambiguous looks at: day and month are both two-digit numbers, so they can be swapped."""


def rule_for(column_type: ColumnType, date_format: str | None = None) -> Rule | None:
    """The rule a column's values must meet; None for text, which always converts.

    A date needs one of DATE_FORMATS. design.py turns any other format into a 422 long before a rule is looked up, so
    here it is a programming error.
    """
    if column_type is ColumnType.TEXT:
        return None
    key = (column_type, date_format if column_type is ColumnType.DATE else None)
    if key not in RULES:
        raise ValueError(f"no casting rule for type {column_type} with format {date_format!r}")
    return RULES[key]


def cast(value: str, column_type: ColumnType, date_format: str | None = None) -> Typed | str | None:
    """The typed value of a raw value (trimmed first), or None if it cannot convert. Text converts to its trimmed self.

    Use it on non-empty values (see is_empty): an empty value is empty, which the checks and the build treat apart from
    a value that fails to convert.
    """
    trimmed = trim(value)
    rule = rule_for(column_type, date_format)
    return trimmed if rule is None else rule.cast(trimmed)
