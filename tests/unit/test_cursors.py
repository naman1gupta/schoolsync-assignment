"""Page cursors (decision 11; A16): a round trip, and every kind of garbage or edit refused."""

from __future__ import annotations

import base64
import contextlib
import json
from collections.abc import Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain.cursors import (
    BIGINT_MAX,
    INT4_MAX,
    INT4_MIN,
    MAX_CURSOR_LENGTH,
    Cursor,
    FailuresCursor,
    InvalidCursor,
    RejectedCursor,
    RowsCursor,
    decode_failures_cursor,
    decode_rejected_cursor,
    decode_rows_cursor,
    encode_cursor,
)

SID = "6f1c2b9e-2f6a-4c1d-9a51-3b8e0c7d4a21"
ROWS = RowsCursor("attendance", 3, "gv_attendance_2026.xlsx", 418, 123_456)
REJECTED = RejectedCursor("attendance", 2, "gv_attendance_2026.xlsx", 3817, 9, "Date")
FAILURES = FailuresCursor(SID, 2, 4, "gv_attendance_2026.xlsx", 3817, 9)
DECODERS = {
    RowsCursor: decode_rows_cursor,
    RejectedCursor: decode_rejected_cursor,
    FailuresCursor: decode_failures_cursor,
}


def wrap(raw: bytes | str) -> str:
    """Encode anything the way a cursor is encoded, to build hostile cursors."""
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def payload(**fields: object) -> str:
    return wrap(json.dumps(fields, separators=(",", ":"), ensure_ascii=False))


ROWS_FIELDS: dict[str, object] = {"k": "rows", "d": "students", "v": 3, "f": "a.csv", "r": 1, "i": 1}


@pytest.mark.parametrize(
    "cursor",
    [
        ROWS,
        REJECTED,
        RejectedCursor("t", 1, "test.csv", 1, 1, None),
        RowsCursor("a" * 63, INT4_MAX, "élèves \U0001f600.csv", INT4_MIN, BIGINT_MAX),
        RowsCursor("t", 1, "", 0, 1),
        FAILURES,
        FailuresCursor(SID, INT4_MAX, 0, "élèves \U0001f600.csv", INT4_MIN, BIGINT_MAX),
    ],
    ids=[
        "rows",
        "rejected",
        "rejected with a null column",
        "limits and non-ASCII",
        "empty file name",
        "failures",
        "failures at the limits",
    ],
)
def test_a_cursor_decodes_to_itself(cursor: Cursor) -> None:
    text = encode_cursor(cursor)

    assert DECODERS[type(cursor)](text) == cursor
    assert "=" not in text
    assert set(text) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


GARBAGE = {
    "empty": "",
    "not base64": "!!!!",
    "padding": encode_cursor(ROWS) + "=",
    "standard base64 alphabet": base64.b64encode(json.dumps(ROWS_FIELDS).encode()).decode(),
    "space inside": encode_cursor(ROWS)[:4] + " " + encode_cursor(ROWS)[4:],
    "impossible length": "AAAAA",
    "too long": "A" * (MAX_CURSOR_LENGTH + 4),
    "not UTF-8": wrap(b"\xff\xfe\xfd"),
    "not JSON": wrap("hello"),
    "JSON array": wrap("[1, 2, 3]"),
    "JSON string": wrap('"rows"'),
    "nested too deep": wrap("[" * 3000),
    "a 3000-digit number": wrap('{"k":"rows","d":"students","v":' + "9" * 3000 + "}"),
    "NaN": wrap('{"k":"rows","d":"students","v":NaN,"f":"a.csv","r":1,"i":1}'),
    "missing a field": payload(k="rows", d="students", v=3, f="a.csv", r=1),
    "no dataset": payload(k="rows", v=3, f="a.csv", r=1, i=1),
    "dataset a number": payload(**{**ROWS_FIELDS, "d": 7}),
    "dataset null": payload(**{**ROWS_FIELDS, "d": None}),
    "an extra field": payload(**ROWS_FIELDS, x=1),
    "a column on /rows": payload(**ROWS_FIELDS, c="Date"),
    "a /rejected cursor": encode_cursor(REJECTED),
    "an unknown kind": payload(**{**ROWS_FIELDS, "k": "jobs"}),
    "version true": payload(**{**ROWS_FIELDS, "v": True}),
    "version 3.0": payload(**{**ROWS_FIELDS, "v": 3.0}),
    "version as text": payload(**{**ROWS_FIELDS, "v": "3"}),
    "version 0": payload(**{**ROWS_FIELDS, "v": 0}),
    "version beyond int4": payload(**{**ROWS_FIELDS, "v": INT4_MAX + 1}),
    "source_row beyond int4": payload(**{**ROWS_FIELDS, "r": INT4_MAX + 1}),
    "source_row below int4": payload(**{**ROWS_FIELDS, "r": INT4_MIN - 1}),
    "raw id 0": payload(**{**ROWS_FIELDS, "i": 0}),
    "raw id beyond bigint": payload(**{**ROWS_FIELDS, "i": BIGINT_MAX + 1}),
    "file name a number": payload(**{**ROWS_FIELDS, "f": 7}),
    "file name null": payload(**{**ROWS_FIELDS, "f": None}),
    "file name with NUL": wrap('{"k":"rows","d":"students","v":3,"f":"a\\u0000","r":1,"i":1}'),
    "file name with a lone surrogate": wrap('{"k":"rows","d":"students","v":3,"f":"a\\udc00","r":1,"i":1}'),
    "repeated key": wrap('{"k":"rows","d":"students","v":3,"f":"a.csv","r":1,"i":1,"i":2}'),
    "spaces in the JSON": wrap('{"k": "rows", "d": "students", "v": 3, "f": "a.csv", "r": 1, "i": 1}'),
    "other key order": payload(v=3, k="rows", d="students", f="a.csv", r=1, i=1),
    "an escaped letter": wrap('{"k":"rows","d":"students","v":3,"f":"\\u0061.csv","r":1,"i":1}'),
}


@pytest.mark.parametrize("text", GARBAGE.values(), ids=GARBAGE.keys())
def test_garbage_is_an_invalid_cursor(text: str) -> None:
    with pytest.raises(InvalidCursor):
        decode_rows_cursor(text)


@pytest.mark.parametrize(
    ("cursor", "decode"),
    [
        (ROWS, decode_rejected_cursor),
        (ROWS, decode_failures_cursor),
        (REJECTED, decode_failures_cursor),
        (FAILURES, decode_rows_cursor),
        (FAILURES, decode_rejected_cursor),
    ],
    ids=["rows on rejected", "rows on failures", "rejected on failures", "failures on rows", "failures on rejected"],
)
def test_a_cursor_is_refused_by_another_endpoint(cursor: Cursor, decode: Callable[[str], Cursor]) -> None:
    with pytest.raises(InvalidCursor, match="this endpoint"):
        decode(encode_cursor(cursor))


FAILURES_FIELDS: dict[str, object] = {"k": "failures", "s": SID, "n": 2, "x": 4, "f": "a.csv", "r": 1, "i": 1}


@pytest.mark.parametrize(
    "fields",
    [
        {**FAILURES_FIELDS, "n": 0},
        {**FAILURES_FIELDS, "n": INT4_MAX + 1},
        {**FAILURES_FIELDS, "x": -1},
        {**FAILURES_FIELDS, "x": True},
        {**FAILURES_FIELDS, "v": 2},
        {key: value for key, value in FAILURES_FIELDS.items() if key != "x"},
        {key: value for key, value in FAILURES_FIELDS.items() if key != "s"},
        {**FAILURES_FIELDS, "s": 7},
    ],
    ids=[
        "run 0",
        "run beyond int4",
        "a negative check index",
        "check index true",
        "a version",
        "no check index",
        "no suggestion",
        "suggestion a number",
    ],
)
def test_a_failures_cursor_with_a_bad_field_is_refused(fields: dict[str, object]) -> None:
    with pytest.raises(InvalidCursor):
        decode_failures_cursor(payload(**fields))


@pytest.mark.parametrize("column", [7, True, ["Date"]], ids=["a number", "true", "a list"])
def test_a_rejected_cursor_column_must_be_text_or_null(column: object) -> None:
    text = payload(k="rejected", d="students", v=2, f="a.csv", r=1, i=1, c=column)

    with pytest.raises(InvalidCursor):
        decode_rejected_cursor(text)


def test_stray_bits_in_the_last_base64_character_are_refused() -> None:
    """Base64 can spell the same bytes more than one way; only the spelling encode_cursor makes is accepted."""
    text = encode_cursor(
        RowsCursor("tt", 3, "ab.csv", 1, 1)
    )  # 52 bytes of JSON: the last character carries 4 spare bits
    assert len(text) % 4 in (2, 3)
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    padded = text + "=" * (-len(text) % 4)
    twins = [
        text[:-1] + char
        for char in alphabet
        if char != text[-1]
        and base64.urlsafe_b64decode(text[:-1] + char + padded[len(text) :]) == base64.urlsafe_b64decode(padded)
    ]
    assert twins

    for twin in twins:
        with pytest.raises(InvalidCursor):
            decode_rows_cursor(twin)


cursors = st.builds(
    RowsCursor,
    st.from_regex(r"[a-z][a-z0-9_]{0,62}", fullmatch=True),
    st.integers(1, INT4_MAX),
    st.text(st.characters(exclude_categories=["Cs"], exclude_characters="\x00"), max_size=60),
    st.integers(INT4_MIN, INT4_MAX),
    st.integers(1, BIGINT_MAX),
)


@given(cursors)
def test_any_cursor_survives_the_round_trip(cursor: RowsCursor) -> None:
    assert decode_rows_cursor(encode_cursor(cursor)) == cursor


@given(st.text(max_size=200) | st.from_regex(r"[A-Za-z0-9_\-]{0,200}", fullmatch=True))
def test_decoding_any_text_raises_only_invalid_cursor(text: str) -> None:
    with contextlib.suppress(InvalidCursor):
        decode_rows_cursor(text)


@given(cursors, st.data())
def test_an_edited_cursor_is_refused_or_is_exactly_another_cursor(cursor: RowsCursor, data: st.DataObject) -> None:
    """No signature (see app/domain/cursors.py): an edit either breaks the cursor, or makes a genuine cursor for another
    place in data the caller may read anyway. It never makes something the service did not mean."""
    text = encode_cursor(cursor)
    position = data.draw(st.integers(0, len(text) - 1))
    char = data.draw(st.sampled_from("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"))
    edited = text[:position] + char + text[position + 1 :]

    try:
        decoded = decode_rows_cursor(edited)
    except InvalidCursor:
        return
    assert encode_cursor(decoded) == edited
