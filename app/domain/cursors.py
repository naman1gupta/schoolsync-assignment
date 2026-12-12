"""Opaque page cursors for GET /rows, GET /rejected and GET /suggestions/{id}/failures (decision 11; keyset pagination).

A cursor is the base64url form (no padding) of compact JSON: {"k": kind, "d": dataset, "v": version, "f": source_file,
"r": source_row, "i": raw id}, plus "c" (the column) for /rejected. The next page starts just after that row or item.
The cursor pins the dataset and the version, so a paged read never wanders into another dataset or mixes versions; the
API answers 422 when a request names another dataset or version (A16). A /failures cursor is {"k", "s": suggestion id,
"n": run, "x": check index, "f", "r", "i"}: it pins the suggestion and the check run the same way, so a paged read of
a suggestion's failures never mixes it with another suggestion's, or the run it started on with a later one.

Why there is no signature: a cursor grants nothing. Every query that uses one is scoped to the caller's tenant, which
comes from the API key and never from the cursor, and to the version the request reads. Editing f, r or i only moves
where a page starts inside data the caller may already read, and paging would reach it anyway. Editing v names either
a version the request does not read (422) or one of the caller's own versions. So a forged cursor reveals nothing, and
there is no secret to keep, rotate, or lose on a restart. What a cursor does need is protection from accidents: a
truncated copy, one from the other endpoint or another dataset or suggestion, one edited by hand. The decoders accept
exactly what encode_cursor makes and nothing else; anything else is InvalidCursor, which the API answers with a 422
invalid_cursor. The services compare the cursor's dataset or suggestion with the request's.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass
from typing import Final, TypeAlias, TypeVar

from app.domain.design import storable

MAX_CURSOR_LENGTH: Final = 4096
"""Longer input is refused before any decoding. A cursor this service makes is far shorter (about 100 characters, plus
4/3 of the source_file's UTF-8 length)."""

INT4_MIN: Final = -(2**31)
INT4_MAX: Final = 2**31 - 1
BIGINT_MAX: Final = 2**63 - 1

_BASE64URL: Final = re.compile("[A-Za-z0-9_-]+")


class InvalidCursor(ValueError):  # noqa: N818  (the name says what the client sent; the API answers 422)
    """The cursor is not one this service made for this endpoint."""


@dataclass(frozen=True, slots=True)
class RowsCursor:
    """The last row of a /rows page, which is ordered by source_file, source_row, then raw id."""

    dataset: str
    version: int
    source_file: str
    source_row: int
    raw_id: int


@dataclass(frozen=True, slots=True)
class RejectedCursor:
    """The last item of a /rejected page, which is ordered by source_file, source_row, raw id, then column, with the
    null column of a duplicate_id first (A15)."""

    dataset: str
    version: int
    source_file: str
    source_row: int
    raw_id: int
    column: str | None


@dataclass(frozen=True, slots=True)
class FailuresCursor:
    """The last item of a /failures page, which is ordered by check index, source_file, source_row, then raw id, within
    one check run."""

    suggestion_id: str
    run: int
    check_index: int
    source_file: str
    source_row: int
    raw_id: int


Cursor: TypeAlias = RowsCursor | RejectedCursor | FailuresCursor
_C = TypeVar("_C", RowsCursor, RejectedCursor, FailuresCursor)

_KIND: Final = {RowsCursor: "rows", RejectedCursor: "rejected", FailuresCursor: "failures"}


def encode_cursor(cursor: Cursor) -> str:
    """The cursor as an opaque, URL-safe string."""
    payload: dict[str, object] = {"k": _KIND[type(cursor)]}
    if isinstance(cursor, FailuresCursor):
        payload.update({"s": cursor.suggestion_id, "n": cursor.run, "x": cursor.check_index})
    else:
        payload.update({"d": cursor.dataset, "v": cursor.version})
    payload.update({"f": cursor.source_file, "r": cursor.source_row, "i": cursor.raw_id})
    if isinstance(cursor, RejectedCursor):
        payload["c"] = cursor.column
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _payload(text: str, kind: str, keys: frozenset[str]) -> dict[str, object]:
    """The JSON object inside a cursor of this kind. Size and alphabet are checked before anything is decoded."""
    if len(text) > MAX_CURSOR_LENGTH or _BASE64URL.fullmatch(text) is None:
        raise InvalidCursor("not a cursor: send the next_cursor of the previous page unchanged")
    try:
        payload = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, ValueError, RecursionError):
        # ValueError: bad JSON, or an integer beyond Python's digit limit. RecursionError: arrays nested too deep.
        raise InvalidCursor("not a cursor: send the next_cursor of the previous page unchanged") from None
    if not isinstance(payload, dict) or payload.keys() != keys or payload["k"] != kind:
        raise InvalidCursor("not a cursor for this endpoint: send the next_cursor this endpoint returned")
    return payload


def _integer(payload: dict[str, object], key: str, low: int, high: int) -> int:
    value = payload[key]
    if type(value) is not int or not low <= value <= high:  # `type() is`: a JSON true must not pass for 1
        raise InvalidCursor(f"not a cursor: field {key} is out of range")
    return value


def _text(payload: dict[str, object], key: str) -> str:
    value = payload[key]
    if not isinstance(value, str) or not storable(value):
        raise InvalidCursor(f"not a cursor: field {key} is not text")
    return value


def _exactly(cursor: _C, text: str) -> _C:
    """Accept only the exact string encode_cursor makes. This refuses what the field checks cannot see: repeated keys,
    other spacing or key order, escapes written another way, stray base64 bits."""
    if encode_cursor(cursor) != text:
        raise InvalidCursor("not a cursor: send the next_cursor of the previous page unchanged")
    return cursor


_ROWS_KEYS: Final = frozenset({"k", "d", "v", "f", "r", "i"})
_REJECTED_KEYS: Final = _ROWS_KEYS | {"c"}
_FAILURES_KEYS: Final = frozenset({"k", "s", "n", "x", "f", "r", "i"})


def decode_rows_cursor(text: str) -> RowsCursor:
    """The RowsCursor encode_cursor made. InvalidCursor for anything else: garbage, a /rejected cursor, a wrong type,
    an out-of-range number, or any edit at all."""
    payload = _payload(text, _KIND[RowsCursor], _ROWS_KEYS)
    cursor = RowsCursor(
        _text(payload, "d"),
        _integer(payload, "v", 1, INT4_MAX),
        _text(payload, "f"),
        _integer(payload, "r", INT4_MIN, INT4_MAX),
        _integer(payload, "i", 1, BIGINT_MAX),
    )
    return _exactly(cursor, text)


def decode_rejected_cursor(text: str) -> RejectedCursor:
    """The RejectedCursor encode_cursor made; InvalidCursor for anything else (see decode_rows_cursor)."""
    payload = _payload(text, _KIND[RejectedCursor], _REJECTED_KEYS)
    cursor = RejectedCursor(
        _text(payload, "d"),
        _integer(payload, "v", 1, INT4_MAX),
        _text(payload, "f"),
        _integer(payload, "r", INT4_MIN, INT4_MAX),
        _integer(payload, "i", 1, BIGINT_MAX),
        None if payload["c"] is None else _text(payload, "c"),
    )
    return _exactly(cursor, text)


def decode_failures_cursor(text: str) -> FailuresCursor:
    """The FailuresCursor encode_cursor made; InvalidCursor for anything else (see decode_rows_cursor)."""
    payload = _payload(text, _KIND[FailuresCursor], _FAILURES_KEYS)
    cursor = FailuresCursor(
        _text(payload, "s"),
        _integer(payload, "n", 1, INT4_MAX),
        _integer(payload, "x", 0, INT4_MAX),
        _text(payload, "f"),
        _integer(payload, "r", INT4_MIN, INT4_MAX),
        _integer(payload, "i", 1, BIGINT_MAX),
    )
    return _exactly(cursor, text)
