"""Python casting (app.domain.casting) and SQL casting (app.db.sqlcast) agree on every value, for every type and format.

The checks cast in Python and the build casts in SQL, so any disagreement would let a suggestion pass its checks and
then lose rows at build, or the other way round. For each rule, a value must come out the same on both sides: empty
or not, convertible or not, and the same typed value. Hypothesis generates values (free text, text that matches each
pattern, and text built from the characters most likely to disagree); a curated list adds the known traps. Only what
jsonb can't store is left out: NUL and unpaired surrogates (A29).
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import date
from decimal import Decimal

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from psycopg import sql

from app.db.sqlcast import Params, cast_query
from app.domain.casting import RULES, TRIM_CHARS, ColumnType, RuleKey, cast, non_empty, rule_for
from app.domain.design import Column, Meaning

RULE_KEYS: list[RuleKey] = [(ColumnType.TEXT, None), *RULES]
IDS = [f"{column_type}" + (f" {date_format}" if date_format else "") for column_type, date_format in RULE_KEYS]

Outcome = tuple[bool, object, bool]  # (empty, value, failed)


@pytest.fixture(scope="module")
def db(shared_migrated_db: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(shared_migrated_db, autocommit=True) as conn:
        yield conn


def python_cast(key: RuleKey, raw: str | None, empty_values: Sequence[str] = ()) -> Outcome:
    trimmed = non_empty(raw, empty_values)
    if trimmed is None or raw is None:
        return True, None, False
    value = cast(raw, *key)
    return False, value, value is None


def sql_cast(
    conn: psycopg.Connection, key: RuleKey, raws: Sequence[str | None], empty_values: Sequence[str] = ()
) -> list[Outcome]:
    column_type, date_format = key
    column = Column("v", Meaning.OTHER, column_type, True, False, date_format, tuple(empty_values))
    params = Params()
    values = params.add("values", list(raws))
    query = cast_query(
        [column],
        [sql.SQL("u.v")],
        source=sql.SQL("unnest({values}::text[]) WITH ORDINALITY AS u(v, n)").format(values=values),
        keep=sql.SQL("u.n"),
        where=sql.SQL("TRUE"),
        params=params,
    )
    rows = conn.execute(sql.SQL("{query} ORDER BY 1").format(query=query), params).fetchall()
    return [(empty, value, failed) for _n, _raw, empty, value, failed in rows]


def same(python: Outcome, database: Outcome) -> bool:
    """Equal outcomes, with the same Python type, and for a decimal the same digits and scale (1.50 is not 1.5)."""
    if python[0] != database[0] or python[2] != database[2] or type(python[1]) is not type(database[1]):
        return False
    if isinstance(python[1], Decimal):
        return str(python[1]) == str(database[1])
    return python[1] == database[1]


def assert_agree(conn: psycopg.Connection, key: RuleKey, raws: Sequence[str | None], empty: Sequence[str] = ()) -> None:
    database = sql_cast(conn, key, raws, empty)
    disagree = [
        (raw, python_cast(key, raw, empty), got)
        for raw, got in zip(raws, database, strict=True)
        if not same(python_cast(key, raw, empty), got)
    ]
    assert disagree == [], f"{key}: (raw, python, sql) where they disagree"


# -- the curated traps ------------------------------------------------------------------------------------------

TRAPS = [
    # whitespace: the whole trim set, and what is NOT in it
    *(f"{c}12{c}" for c in TRIM_CHARS),
    "12\n",
    "\xa012",
    "12\xa0",
    "12\u2028",
    "\u200b12",
    "1\u200b2",
    " ",
    "",
    # digits that aren't ASCII
    "\uff11\uff12",
    "\u0661\u0662",
    "1\uff12",
    # letters that fold into ASCII in some case mappings
    "ye\u017f",
    "\u017fep",
    "\u212a",
    "ok\u212a",
    "tr\u0131e",
    "TRUE",
    "\u0130",
    "\u0131",
    "Y",
    "nO",
    "T",
    "1",
    "0",
    "yes ",
    # numbers
    "5.",
    ".5",
    "+.5",
    "-.5",
    "+5",
    "-5",
    "0078",
    "-0",
    "-0.0",
    "+0",
    "1.50",
    "00.5",
    "1e3",
    "1,000",
    ".",
    "+",
    "--5",
    "+-5",
    "NaN",
    "Infinity",
    "-Infinity",
    "9223372036854775807",
    "9223372036854775808",
    "-9223372036854775808",
    "-9223372036854775809",
    "00000000000000000000009223372036854775807",
    "99999999999999999999",
    "12345678901234567890.123456789",
    # dates, in and around every format
    "29/02/2024",
    "29/02/2023",
    "29/02/1900",
    "29/02/2000",
    "31/04/2026",
    "30/04/2026",
    "00/01/2026",
    "01/00/2026",
    "01/13/2026",
    "13/01/2026",
    "01/01/0000",
    "01/01/0001",
    "31/12/9999",
    "5/7/2026",
    "05/07/26",
    "05/07/2026 ",
    "2026-07-05",
    "2026-02-29",
    "2024-02-29",
    "0000-01-01",
    "07-05-2026",
    "07/05/2026",
    "05-Jul-2026",
    "05-JUL-2026",
    "05-jul-2026",
    "05-July-2026",
    "29-Feb-2023",
    "29-Feb-2024",
    "31-Apr-2026",
    "05-Jux-2026",
    "05-Ju\u0142-2026",
    "05-\u017fep-2026",
    "05-Sep-2026",
    "05-Dec-2026",
    "0\uff15/07/2026",
]


@pytest.mark.parametrize("key", RULE_KEYS, ids=IDS)
def test_the_curated_traps_cast_alike(db: psycopg.Connection, key: RuleKey) -> None:
    assert_agree(db, key, [*TRAPS, None])


@pytest.mark.parametrize("key", RULE_KEYS, ids=IDS)
def test_empty_values_match_alike(db: psycopg.Connection, key: RuleKey) -> None:
    empty_values = ["AB", "NA", "-", "n/a", " x"]
    assert_agree(db, key, ["AB", " AB ", "ab", "NA\t", "-", "n/a", "N/A", " x", "x", "", "  ", None], empty_values)


def test_numeric_limits_cast_alike(db: psycopg.Connection) -> None:
    """At numeric's limits (A7): within them a value converts, one digit past them it can't, and nothing raises."""
    whole, fraction = 131_072, 16_383
    values = [
        "9" * whole,
        "9" * (whole + 1),
        "0" * 5 + "9" * whole,
        "1." + "5" * fraction,
        "1." + "5" * (fraction + 1),
        "-" + "9" * whole + "." + "9" * fraction,
    ]
    assert_agree(db, (ColumnType.DECIMAL, None), values)
    assert_agree(db, (ColumnType.INTEGER, None), values)


# -- generated values -------------------------------------------------------------------------------------------

STORABLE = st.characters(exclude_categories=["Cs"], exclude_characters="\x00")
TRICKY = st.sampled_from(
    [
        *"0123456789+-./ \t\n\x0b\x0c\r",
        "\xa0",
        "\u2028",
        "\u200b",
        "\u0661",
        "\uff11",
        "\u017f",
        "\u212a",
        "\u0131",
        "\u0130",
        "e",
        "E",
        "y",
        "s",
        "J",
        "a",
        "n",
    ]
)
WHITESPACE = st.text(alphabet=st.sampled_from([*TRIM_CHARS, "\xa0"]), max_size=2)


def values_for(key: RuleKey) -> st.SearchStrategy[str]:
    rule = rule_for(*key)
    shaped = [st.just("")] if rule is None else [st.from_regex(rule.pattern, fullmatch=True, alphabet=STORABLE)]
    core = st.one_of(st.text(STORABLE, max_size=16), st.text(TRICKY, max_size=12), *shaped)
    return st.builds(lambda before, value, after: before + value + after, WHITESPACE, core, WHITESPACE)


@pytest.mark.parametrize("key", RULE_KEYS, ids=IDS)
@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(data=st.data())
def test_python_and_sql_casting_agree(db: psycopg.Connection, key: RuleKey, data: st.DataObject) -> None:
    raws = data.draw(st.lists(values_for(key), min_size=1, max_size=25))

    assert_agree(db, key, raws)


def test_the_typed_values_have_the_types_the_clean_table_uses(db: psycopg.Connection) -> None:
    """A spot check that `same` compares like with like: bigint as int, numeric as Decimal, date as date."""
    assert sql_cast(db, (ColumnType.INTEGER, None), ["0078"]) == [(False, 78, False)]
    assert sql_cast(db, (ColumnType.DECIMAL, None), ["+.50"]) == [(False, Decimal("0.50"), False)]
    assert sql_cast(db, (ColumnType.BOOLEAN, None), ["Yes"]) == [(False, True, False)]
    assert sql_cast(db, (ColumnType.DATE, "DD-Mon-YYYY"), ["05-jUL-2026"]) == [(False, date(2026, 7, 5), False)]
    assert sql_cast(db, (ColumnType.DATE, "DD/MM/YYYY"), ["31/02/2026"]) == [(False, None, True)]
    assert sql_cast(db, (ColumnType.TEXT, None), ["  A b  "]) == [(False, "A b", False)]
