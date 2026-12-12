"""Casting (openapi.yaml "Converting values"; decision 2; A7): accept and reject tables per type, then properties."""

from __future__ import annotations

import re
import string
from datetime import date
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain.casting import (
    BIGINT_MAX,
    BIGINT_MIN,
    DATE_FORMATS,
    MONTHS,
    NUMERIC_MAX_FRACTION_DIGITS,
    NUMERIC_MAX_INTEGER_DIGITS,
    RULES,
    TRIM_CHARS,
    ColumnType,
    any_case,
    ascii_lower,
    cast,
    is_empty,
    non_empty,
    rule_for,
    swapped_is_real,
    trim,
)

INTEGER, DECIMAL, BOOLEAN, DATE, TEXT = (
    ColumnType.INTEGER,
    ColumnType.DECIMAL,
    ColumnType.BOOLEAN,
    ColumnType.DATE,
    ColumnType.TEXT,
)

# -- whitespace -------------------------------------------------------------------------------------------------

TRIMMED = [" ", "\t", "\n", "\r", "\f", "\v"]
# Python's str.isspace() is true for every one of these, so str.strip() would remove them. We keep them (decision 2).
KEPT = ["\u00a0", "\u2003", "\u3000", "\u0085", "\u1680", "\u2028", "\x1c", "\x1d", "\x1e", "\x1f"]


@pytest.mark.parametrize("space", TRIMMED, ids=repr)
def test_trim_removes_each_ascii_whitespace(space: str) -> None:
    assert trim(f"{space}{space}7{space}") == "7"
    assert cast(f"{space}7{space}", INTEGER) == 7
    assert is_empty(space * 3)


@pytest.mark.parametrize("space", KEPT, ids=lambda space: f"U+{ord(space):04X}")
def test_trim_keeps_every_other_space_that_str_strip_would_remove(space: str) -> None:
    assert space.isspace()
    assert trim(f"{space}7{space}") == f"{space}7{space}"
    assert cast(f"{space}7", INTEGER) is None
    assert not is_empty(space)


def test_a_trailing_newline_is_trimmed_but_an_inner_one_is_not() -> None:
    assert cast("12\n", INTEGER) == 12
    assert cast("1\n2", INTEGER) is None


def test_a_rule_refuses_a_trailing_newline_although_python_dollar_accepts_it() -> None:
    rule = RULES[(INTEGER, None)]
    assert re.match(rule.pattern, "12\n") is not None  # the trap: Python's $ matches before a final newline
    assert rule.cast("12\n") is None  # fullmatch does not


# -- emptiness --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "empty_values", "expected"),
    [
        (None, (), None),  # missing key or JSON null
        ("", (), None),
        (" \t\n", (), None),
        ("AB", ("AB",), None),
        ("  AB\t", ("AB",), None),  # compared after trimming
        ("ab", ("AB",), "ab"),  # case-sensitive (A20)
        ("A B", ("AB",), "A B"),
        (" 5 ", ("AB",), "5"),
        ("\u00a0", (), "\u00a0"),  # not one of our whitespace characters
    ],
)
def test_empty_means_missing_whitespace_or_a_listed_value(
    raw: str | None, empty_values: tuple[str, ...], expected: str | None
) -> None:
    assert non_empty(raw, empty_values) == expected
    assert is_empty(raw, empty_values) is (expected is None)


# -- integer ----------------------------------------------------------------------------------------------------

INTEGERS = [
    ("0078", 78),
    ("+5", 5),
    ("-0", 0),
    ("00", 0),
    ("-12", -12),
    (" 42\t", 42),
    ("9223372036854775807", BIGINT_MAX),
    ("-9223372036854775808", BIGINT_MIN),
    ("+0009223372036854775807", BIGINT_MAX),  # leading zeros don't count towards the limit
    ("0" * 5000 + "1", 1),  # nor towards int()'s 4,300-digit limit
]

NOT_INTEGERS = [
    "1,000",
    "1e5",
    "5.",
    ".5",
    "+.5",
    "5.0",
    "1 000",
    "1_000",  # int() would accept this
    "0x1F",
    "+",
    "-",
    "",
    "+-5",
    "--5",
    "9223372036854775808",  # bigint max + 1
    "-9223372036854775809",  # bigint min - 1
    "1" * 5000,
    "\uff11\uff12",  # fullwidth 12: int() would accept this
    "\u0661\u0662",  # Arabic-Indic 12: int() would accept this
    "\u00b2",  # superscript two
]


@pytest.mark.parametrize(("raw", "expected"), INTEGERS, ids=lambda value: repr(value)[:24])
def test_integer_accepts(raw: str, expected: int) -> None:
    assert cast(raw, INTEGER) == expected


@pytest.mark.parametrize("raw", NOT_INTEGERS, ids=lambda value: repr(value)[:24])
def test_integer_refuses(raw: str) -> None:
    assert cast(raw, INTEGER) is None


def test_python_int_alone_would_accept_unicode_digits_and_underscores() -> None:
    """Why the regex runs before int(): int() is more forgiving than the contract."""
    assert int("\uff11\uff12") == 12
    assert int("\u0661\u0662") == 12
    assert int("1_000") == 1000


# -- decimal ----------------------------------------------------------------------------------------------------

DECIMALS = [
    ("78.5", "78.5"),
    (".5", "0.5"),
    ("+.5", "0.5"),
    ("-.5", "-0.5"),
    ("100", "100"),
    ("0078", "78"),
    ("07.50", "7.50"),  # the scale is kept, as numeric keeps it
    ("-0", "0"),
    ("-0.0", "0.0"),  # no negative zero
    ("1" * NUMERIC_MAX_INTEGER_DIGITS, "1" * NUMERIC_MAX_INTEGER_DIGITS),
    ("000" + "1" * NUMERIC_MAX_INTEGER_DIGITS, "1" * NUMERIC_MAX_INTEGER_DIGITS),
    ("0." + "1" * NUMERIC_MAX_FRACTION_DIGITS, "0." + "1" * NUMERIC_MAX_FRACTION_DIGITS),
]

NOT_DECIMALS = [
    "5.",
    ".",
    "+.",
    "1e5",
    "1E5",
    "1,000.5",
    "1.2.3",
    "..5",
    "NaN",
    "Infinity",
    "-",
    "",
    "\u0661.\u0665",
    "1" * (NUMERIC_MAX_INTEGER_DIGITS + 1),
    "0." + "1" * (NUMERIC_MAX_FRACTION_DIGITS + 1),
]


@pytest.mark.parametrize(("raw", "expected"), DECIMALS, ids=lambda value: repr(value)[:24])
def test_decimal_accepts(raw: str, expected: str) -> None:
    value = cast(raw, DECIMAL)
    assert isinstance(value, Decimal)
    assert str(value) == expected


@pytest.mark.parametrize("raw", NOT_DECIMALS, ids=lambda value: repr(value)[:24])
def test_decimal_refuses(raw: str) -> None:
    assert cast(raw, DECIMAL) is None


# -- boolean ----------------------------------------------------------------------------------------------------

BOOLEANS = [
    *((word, True) for word in ("y", "Y", "yes", "YES", "Yes", "yEs", "true", "TRUE", "True", "tRuE", "t", "T", "1")),
    *((word, False) for word in ("n", "N", "no", "NO", "No", "false", "FALSE", "False", "f", "F", "0")),
]

NOT_BOOLEANS = [
    "yes!",
    "ye",
    "tru",
    "2",
    "-1",
    "01",
    "on",
    "off",
    "",
    "ye\u017f",  # LATIN SMALL LETTER LONG S: re.IGNORECASE would read it as "s"
    "\uff59\uff45\uff53",  # fullwidth "yes"
    "tr\u03c5e",  # GREEK SMALL LETTER UPSILON for "u"
    "\u212a",  # KELVIN SIGN: str.lower() makes it "k"
]


@pytest.mark.parametrize(("raw", "expected"), BOOLEANS)
def test_boolean_accepts_any_ascii_case(raw: str, expected: bool) -> None:
    assert cast(raw, BOOLEAN) is expected


@pytest.mark.parametrize("raw", NOT_BOOLEANS, ids=ascii)
def test_boolean_refuses(raw: str) -> None:
    assert cast(raw, BOOLEAN) is None


def test_case_folding_is_ascii_only() -> None:
    kelvin, long_s = "\u212a", "\u017f"
    assert kelvin.lower() == "k"  # what str.lower() does
    assert ascii_lower(kelvin) == kelvin  # what we do
    assert re.fullmatch("k", kelvin, re.IGNORECASE)  # what re.IGNORECASE does
    assert re.fullmatch(any_case("k"), kelvin) is None
    assert re.fullmatch("yes", "ye" + long_s, re.IGNORECASE)
    assert re.fullmatch(any_case("yes"), "ye" + long_s) is None


# -- date -------------------------------------------------------------------------------------------------------

DATES = [
    ("DD/MM/YYYY", "29/02/2028", date(2028, 2, 29)),  # a leap year
    ("DD/MM/YYYY", "05/07/2026", date(2026, 7, 5)),
    ("DD/MM/YYYY", "01/01/0001", date(1, 1, 1)),
    ("DD/MM/YYYY", "31/12/9999", date(9999, 12, 31)),
    ("MM/DD/YYYY", "02/29/2028", date(2028, 2, 29)),
    ("MM/DD/YYYY", "07/05/2026", date(2026, 7, 5)),
    ("DD-MM-YYYY", "28-03-2015", date(2015, 3, 28)),
    ("MM-DD-YYYY", "12-31-2026", date(2026, 12, 31)),
    ("YYYY-MM-DD", "2026-06-16", date(2026, 6, 16)),
    ("YYYY-MM-DD", "2000-02-29", date(2000, 2, 29)),  # divisible by 400: a leap year
    ("DD-Mon-YYYY", "05-Jul-2026", date(2026, 7, 5)),
    ("DD-Mon-YYYY", "05-JUL-2026", date(2026, 7, 5)),
    ("DD-Mon-YYYY", "05-jul-2026", date(2026, 7, 5)),
    ("DD-Mon-YYYY", "05-jUl-2026", date(2026, 7, 5)),
    ("DD-Mon-YYYY", "31-Dec-2026", date(2026, 12, 31)),
    ("DD-Mon-YYYY", "29-feb-2028", date(2028, 2, 29)),
]

NOT_DATES = [
    ("DD/MM/YYYY", "29/02/2027"),  # not a leap year
    ("DD/MM/YYYY", "29/02/1900"),  # divisible by 100, not by 400
    ("DD/MM/YYYY", "31/04/2026"),  # April has 30 days
    ("DD/MM/YYYY", "00/01/2026"),
    ("DD/MM/YYYY", "01/00/2026"),
    ("DD/MM/YYYY", "01/13/2026"),
    ("DD/MM/YYYY", "01/01/0000"),  # there is no year 0
    ("DD/MM/YYYY", "5/7/2026"),  # the format needs two digits
    ("DD/MM/YYYY", "05/07/26"),
    ("DD/MM/YYYY", "05/07/02026"),
    ("DD/MM/YYYY", "05-07-2026"),
    ("DD/MM/YYYY", "2026-07-05"),  # the 125 GV attendance values
    ("DD/MM/YYYY", "05/07/2026 10:00"),
    ("DD/MM/YYYY", "\u0660\u0665/\u0660\u0667/\u0662\u0660\u0662\u0666"),  # Arabic-Indic digits
    ("MM/DD/YYYY", "13/01/2026"),
    ("MM/DD/YYYY", "29/02/2028"),
    ("DD-MM-YYYY", "31-02-2026"),
    ("MM-DD-YYYY", "02-30-2026"),
    ("YYYY-MM-DD", "2027-02-29"),
    ("YYYY-MM-DD", "0000-01-01"),
    ("YYYY-MM-DD", "2026-6-16"),
    ("DD-Mon-YYYY", "05-July-2026"),
    ("DD-Mon-YYYY", "05-Sept-2026"),
    ("DD-Mon-YYYY", "5-Jul-2026"),
    ("DD-Mon-YYYY", "05-Jul-26"),
    ("DD-Mon-YYYY", "05-07-2026"),
    ("DD-Mon-YYYY", "05/Jul/2026"),
    ("DD-Mon-YYYY", "31-Apr-2026"),
    ("DD-Mon-YYYY", "05-\uff2a\uff35\uff2c-2026"),  # fullwidth JUL
]


@pytest.mark.parametrize(("date_format", "raw", "expected"), DATES)
def test_date_accepts(date_format: str, raw: str, expected: date) -> None:
    assert cast(raw, DATE, date_format) == expected


@pytest.mark.parametrize(("date_format", "raw"), NOT_DATES, ids=ascii)
def test_date_refuses(date_format: str, raw: str) -> None:
    assert cast(raw, DATE, date_format) is None


def test_every_format_has_an_accepted_example() -> None:
    assert {date_format for date_format, _, _ in DATES} == set(DATE_FORMATS)


# -- the rule table ---------------------------------------------------------------------------------------------


def test_text_always_converts_to_the_trimmed_text() -> None:
    assert rule_for(TEXT) is None
    assert cast("  Aditya Kulkarni \t", TEXT) == "Aditya Kulkarni"


def test_a_format_matters_only_for_a_date() -> None:
    assert rule_for(INTEGER, "DD/MM/YYYY") is RULES[(INTEGER, None)]


@pytest.mark.parametrize("date_format", [None, "dd/mm/yyyy", "YYYY/MM/DD", ""])
def test_a_date_without_a_known_format_has_no_rule(date_format: str | None) -> None:
    with pytest.raises(ValueError, match="no casting rule"):
        rule_for(DATE, date_format)


def _outside_brackets(pattern: str) -> str:
    return re.sub(r"\[[^\]]*\]", "", pattern)


@pytest.mark.parametrize("key", list(RULES), ids=lambda key: f"{key[0]}-{key[1]}")
def test_each_pattern_uses_only_syntax_python_and_postgres_read_alike(key: tuple[ColumnType, str | None]) -> None:
    pattern = RULES[key].pattern
    assert pattern.startswith("^")
    assert pattern.endswith("$")
    assert "\\" not in pattern  # no \d, \s, \b, \.: escapes mean different things in the two engines
    assert "(?" not in pattern  # no lookarounds, named groups or inline flags
    assert set(_outside_brackets(pattern)) <= set("^$()|?+{}0123456789/-")
    for bracket in re.findall(r"\[([^\]]*)\]", pattern):
        assert set(bracket) <= set(string.ascii_letters + string.digits + "+-.")


def test_month_names_are_spelled_out_in_both_cases() -> None:
    pattern = RULES[(DATE, "DD-Mon-YYYY")].pattern
    assert all(any_case(month) in pattern for month in MONTHS)
    assert any_case("jan") == "[Jj][Aa][Nn]"
    assert any_case("1") == "1"


# -- properties -------------------------------------------------------------------------------------------------

_KEYS = [(TEXT, None), *RULES]
_NUMBERISH = st.from_regex(r"[ +\-.0-9eE,_\u0660-\u0669\uff10-\uff19]{0,40}", fullmatch=True)


@given(st.text() | _NUMBERISH, st.sampled_from(_KEYS))
def test_cast_never_raises(value: str, key: tuple[ColumnType, str | None]) -> None:
    cast(value, *key)


@given(st.text())
def test_trim_is_idempotent_and_leaves_no_trim_character_at_either_end(value: str) -> None:
    once = trim(value)
    assert trim(once) == once
    assert not once.startswith(tuple(TRIM_CHARS))
    assert not once.endswith(tuple(TRIM_CHARS))


@given(st.integers(min_value=BIGINT_MIN, max_value=BIGINT_MAX))
def test_every_bigint_casts_to_itself(number: int) -> None:
    assert cast(str(number), INTEGER) == number


@given(
    st.integers(min_value=BIGINT_MAX + 1, max_value=10**40) | st.integers(min_value=-(10**40), max_value=BIGINT_MIN - 1)
)
def test_beyond_a_bigint_cannot_convert(number: int) -> None:
    assert cast(str(number), INTEGER) is None


@given(
    st.integers(min_value=0, max_value=20).flatmap(
        lambda places: st.decimals(
            min_value=Decimal("-1e30"), max_value=Decimal("1e30"), places=places, allow_nan=False, allow_infinity=False
        )
    )
)
def test_a_decimal_written_out_casts_to_exactly_itself(number: Decimal) -> None:
    assert cast(format(number, "f"), DECIMAL) == number


def _written(day: date, date_format: str, upper: list[bool]) -> str:
    """The date as a person would write it in the format, with the month name in a random case."""
    dd, mm, yyyy = f"{day.day:02d}", f"{day.month:02d}", f"{day.year:04d}"
    month = MONTHS[day.month - 1]
    name = "".join(char.upper() if up else char for char, up in zip(month, upper, strict=True))
    return {
        "DD/MM/YYYY": f"{dd}/{mm}/{yyyy}",
        "MM/DD/YYYY": f"{mm}/{dd}/{yyyy}",
        "DD-MM-YYYY": f"{dd}-{mm}-{yyyy}",
        "MM-DD-YYYY": f"{mm}-{dd}-{yyyy}",
        "YYYY-MM-DD": f"{yyyy}-{mm}-{dd}",
        "DD-Mon-YYYY": f"{dd}-{name}-{yyyy}",
    }[date_format]


@given(st.dates(), st.sampled_from(DATE_FORMATS), st.lists(st.booleans(), min_size=3, max_size=3))
def test_any_date_written_in_a_format_casts_back_to_itself(day: date, date_format: str, upper: list[bool]) -> None:
    assert cast(_written(day, date_format, upper), DATE, date_format) == day


@given(st.dates())
def test_a_dd_mm_date_is_ambiguous_exactly_when_its_day_is_at_most_12(day: date) -> None:
    rule = RULES[(DATE, "DD/MM/YYYY")]
    match = rule.regex.fullmatch(_written(day, "DD/MM/YYYY", [False] * 3))
    assert match is not None
    assert swapped_is_real(match, rule.parts) is (day.day <= 12)
