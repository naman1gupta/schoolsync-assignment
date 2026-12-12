"""SQL casting, generated from app.domain.casting's rule table, so a build converts exactly as the checks do
(decision 1).

For each column of a design, cast_query writes SQL that turns its raw text (`row_data ->> key`) into:
- the trimmed text: btrim with exactly casting.TRIM_CHARS, never btrim's default (decision 2);
- `empty`: missing, whitespace only, or one of the column's empty_values (casting.non_empty);
- `value`: the typed value, or NULL when the column is empty or the value can't convert;
- `failed`: the value is not empty and can't convert (a type_cast failure at check time, cannot_convert at build).

Nothing here can raise, whatever the text (decision 7). Every cast to numeric, bigint or integer sits inside a CASE
whose WHEN has already proved the text is digits of the right shape and size: PostgreSQL evaluates a CASE's branches in
order, but gives no such promise for the two sides of an AND, so each guard is its own CASE. Impossible dates go through
make_date_or_null (migration 0001), which returns NULL. NaN and Infinity can't appear: no pattern matches them.

Case folding is ASCII-only, as in Python: translate() with the ASCII alphabets, never lower(), whose result depends
on the collation. Today the patterns already admit only ASCII letters before anything is folded (so lower() would give
the same answers, and the parity test can't tell them apart); translate() keeps that true if a pattern ever loosens.

Composed with psycopg.sql only. Every value (each key, the trim set, empty_values, each pattern, each limit, the word
and month lists) is a named placeholder whose value goes into the caller's Params; only the shape of the SQL is code.

Speed: PostgreSQL does not share common subexpressions, so an expression used three times is computed three times. The
raw text, the trimmed text and the typed value are each computed once per row, in a LATERAL subquery with OFFSET 0
(which keeps the planner from inlining it back into every place it is used). The planner likes to put a Memoize node
over such a subquery; every row is different, so it only costs time, and the build turns it off (enable_memoize).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from psycopg import sql

from app.domain.casting import (
    ASCII_LOWERCASE,
    ASCII_UPPERCASE,
    BIGINT_MAX,
    BIGINT_MAX_DIGITS,
    BIGINT_MIN,
    MONTHS,
    NUMERIC_MAX_FRACTION_DIGITS,
    NUMERIC_MAX_INTEGER_DIGITS,
    TRIM_CHARS,
    TRUE_WORDS,
    ColumnType,
    DatePart,
    Rule,
    rule_for,
)
from app.domain.design import Column

SQL_TYPES: Final = {
    ColumnType.TEXT: sql.SQL("text"),
    ColumnType.INTEGER: sql.SQL("bigint"),
    ColumnType.DECIMAL: sql.SQL("numeric"),
    ColumnType.BOOLEAN: sql.SQL("boolean"),
    ColumnType.DATE: sql.SQL("date"),
}
"""The clean table's column type for each column type: bigint for integers (A7), numeric (exact) for decimals."""


class Params(dict[str, object]):
    """The values of a query's named placeholders. add() stores a value under a new name and returns its placeholder;
    constant() reuses one name per shared constant (the trim set, the alphabets, ...)."""

    def add(self, prefix: str, value: object) -> sql.Placeholder:
        name = f"{prefix}_{len(self)}"
        self[name] = value
        return sql.Placeholder(name)

    def constant(self, name: str, value: object) -> sql.Placeholder:
        if name in self and self[name] != value:
            raise ValueError(f"placeholder {name} already holds another value")
        self[name] = value
        return sql.Placeholder(name)


def _ascii_lower(text: sql.Composable, params: Params) -> sql.Composable:
    return sql.SQL("translate({text}, {upper}, {lower})").format(
        text=text,
        upper=params.constant("ascii_upper", ASCII_UPPERCASE),
        lower=params.constant("ascii_lower", ASCII_LOWERCASE),
    )


def _integer(t: sql.Composable, rule: Rule, params: Params) -> sql.Composable:
    """casting._to_integer: the pattern, at most 19 digits once the sign and leading zeros are gone, then the bigint
    range checked on the exact numeric before the cast."""
    return sql.SQL(
        "CASE WHEN {t} ~ {pattern} THEN"
        " CASE WHEN length(ltrim(ltrim({t}, {signs}), {zero})) <= {digits} THEN"
        " CASE WHEN {t}::numeric BETWEEN {low} AND {high} THEN {t}::numeric::bigint END END END"
    ).format(
        t=t,
        pattern=params.add("pattern", rule.pattern),
        signs=params.constant("signs", "+-"),
        zero=params.constant("zero", "0"),
        digits=params.constant("bigint_digits", BIGINT_MAX_DIGITS),
        low=params.constant("bigint_min", BIGINT_MIN),
        high=params.constant("bigint_max", BIGINT_MAX),
    )


def _decimal(t: sql.Composable, rule: Rule, params: Params) -> sql.Composable:
    """casting._to_decimal: the pattern, then numeric's limits on the digits before and after the point. Both length
    tests are safe to evaluate in any order; the cast is reached only through the CASE."""
    return sql.SQL(
        "CASE WHEN {t} ~ {pattern} THEN"
        " CASE WHEN length(ltrim(split_part(ltrim({t}, {signs}), {point}, 1), {zero})) <= {whole}"
        " AND length(split_part({t}, {point}, 2)) <= {fraction} THEN {t}::numeric END END"
    ).format(
        t=t,
        pattern=params.add("pattern", rule.pattern),
        signs=params.constant("signs", "+-"),
        point=params.constant("point", "."),
        zero=params.constant("zero", "0"),
        whole=params.constant("numeric_whole_digits", NUMERIC_MAX_INTEGER_DIGITS),
        fraction=params.constant("numeric_fraction_digits", NUMERIC_MAX_FRACTION_DIGITS),
    )


def _boolean(t: sql.Composable, rule: Rule, params: Params) -> sql.Composable:
    """casting._to_boolean: the pattern, then true exactly when the ASCII-lowered word is a TRUE_WORD."""
    return sql.SQL("CASE WHEN {t} ~ {pattern} THEN {lowered} = ANY({true_words}::text[]) END").format(
        t=t,
        pattern=params.add("pattern", rule.pattern),
        lowered=_ascii_lower(t, params),
        true_words=params.constant("true_words", list(TRUE_WORDS)),
    )


def date_spans(date_format: str) -> dict[DatePart, tuple[int, int]]:
    """Where each part of a date sits (1-based start, length) in a value that matched the format's pattern. Every date
    pattern is fixed-width (a 2-digit day and month, a 3-letter month name, a 4-digit year: casting._DAY, _MONTH,
    _MONTH_NAME, _YEAR), so a part's place in the format string is its place in the value. tests/db/test_sqlcast.py
    proves the result equals the Python cast, which reads the regex's groups."""
    tokens: dict[DatePart, str] = {"day": "DD", "month": "Mon" if "Mon" in date_format else "MM", "year": "YYYY"}
    return {part: (date_format.index(token) + 1, len(token)) for part, token in tokens.items()}


def _date(t: sql.Composable, rule: Rule, date_format: str, params: Params) -> sql.Composable:
    """casting._date_rule: the pattern, then the parts read by position (date_spans). A month name counts as its
    number (Jan is 1). make_date_or_null gives NULL for a day that doesn't exist. Testing with ~ and cutting with
    substr is about twice as fast as regexp_match, which builds an array per value."""
    spans = date_spans(date_format)

    def part(name: DatePart) -> sql.Composable:
        start, length = spans[name]
        return sql.SQL("substr({t}, {start}, {length})").format(
            t=t, start=params.add("start", start), length=params.add("length", length)
        )

    if spans["month"][1] == 3:  # DD-Mon-YYYY
        month: sql.Composable = sql.SQL("array_position({months}::text[], {name})").format(
            months=params.constant("months", list(MONTHS)), name=_ascii_lower(part("month"), params)
        )
    else:
        month = sql.SQL("{month}::integer").format(month=part("month"))
    return sql.SQL(
        "CASE WHEN {t} ~ {pattern} THEN make_date_or_null({year}::integer, {month}, {day}::integer) END"
    ).format(t=t, pattern=params.add("pattern", rule.pattern), year=part("year"), month=month, day=part("day"))


def cast_query(
    columns: Sequence[Column],
    raws: Sequence[sql.Composable],
    *,
    source: sql.Composable,
    keep: sql.Composable,
    where: sql.Composable,
    params: Params,
) -> sql.Composed:
    """A SELECT over `source` giving `keep`, then for each column i: raw_i, empty_i, value_i and failed_i.

    `raws[i]` is the SQL for column i's raw text (NULL when missing), written against `source`. The build passes
    `r.row_data ->> %(key_i)s` over raw_records r; the parity test passes the elements of an array. `where` filters
    `source` (use sql.SQL("TRUE") for none).
    """
    if len(raws) != len(columns):
        raise ValueError("one raw expression per column")
    raw_list, trimmed_list, value_list, outputs = [], [], [], []
    for i, (column, raw) in enumerate(zip(columns, raws, strict=True)):
        raw_list.append(sql.SQL("{raw} AS {name}").format(raw=raw, name=sql.Identifier(f"raw_{i}")))
        raw_ref = sql.SQL("x.{}").format(sql.Identifier(f"raw_{i}"))
        trimmed_list.append(
            sql.SQL("btrim({raw}, {chars}) AS {name}").format(
                raw=raw_ref, chars=params.constant("trim_chars", TRIM_CHARS), name=sql.Identifier(f"t_{i}")
            )
        )
        t = sql.SQL("y.{}").format(sql.Identifier(f"t_{i}"))
        rule = rule_for(column.type, column.format)
        if rule is None:
            value: sql.Composable = t
        elif column.type is ColumnType.INTEGER:
            value = _integer(t, rule, params)
        elif column.type is ColumnType.DECIMAL:
            value = _decimal(t, rule, params)
        elif column.type is ColumnType.BOOLEAN:
            value = _boolean(t, rule, params)
        else:
            if column.format is None:
                raise ValueError("a date column needs a format")
            value = _date(t, rule, column.format, params)
        value_list.append(sql.SQL("{value} AS {name}").format(value=value, name=sql.Identifier(f"v_{i}")))

        v = sql.SQL("z.{}").format(sql.Identifier(f"v_{i}"))
        empty = sql.SQL("({t} IS NULL OR {t} = '' OR {t} = ANY({empty_values}::text[]))").format(
            t=t, empty_values=params.add("empty_values", list(column.empty_values))
        )
        outputs.append(
            sql.SQL(
                "{raw} AS {raw_name}, {empty} AS {empty_name},"
                " CASE WHEN {empty} THEN NULL ELSE {v} END AS {value_name},"
                " (NOT {empty} AND {v} IS NULL) AS {failed_name}"
            ).format(
                raw=raw_ref,
                raw_name=sql.Identifier(f"raw_{i}"),
                empty=empty,
                empty_name=sql.Identifier(f"empty_{i}"),
                v=v,
                value_name=sql.Identifier(f"value_{i}"),
                failed_name=sql.Identifier(f"failed_{i}"),
            )
        )

    def stage(items: Sequence[sql.Composable], alias: str) -> sql.Composable:
        if not items:
            return sql.SQL("")
        return sql.SQL(" CROSS JOIN LATERAL (SELECT {items} OFFSET 0) AS {alias}").format(
            items=sql.SQL(", ").join(items), alias=sql.Identifier(alias)
        )

    select_list = sql.SQL(", ").join([keep, *outputs]) if outputs else keep
    return sql.SQL("SELECT {select} FROM {source}{x}{y}{z} WHERE {where}").format(
        select=select_list,
        source=source,
        x=stage(raw_list, "x"),
        y=stage(trimmed_list, "y"),
        z=stage(value_list, "z"),
        where=where,
    )
