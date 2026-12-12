"""Raw rows read straight from the seed's .sql.gz files, as raw_records would hold them: no database, no server.

seed/load_seed.py's own read_copy_block finds each file's COPY block (imported, not copied: seed/** is not ours to
change). Each data line becomes a RawRow: the COPY text format unescaped strictly, row_data parsed as `->>` would read
it, and the line's position in load order as the raw id, which is what BIGSERIAL assigns when the loader runs term 1
and then term 2.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable
from functools import cache
from pathlib import Path

from app.config import ROOT
from app.domain.checks import RawRow, RowRef
from seed.load_seed import read_copy_block

SEED = ROOT / "seed"
TERM_FILES: dict[int, list[Path]] = {1: sorted(SEED.glob("*.sql.gz")), 2: sorted((SEED / "term_2").glob("*.sql.gz"))}
COLUMNS = ("tenant_id", "dataset", "source_file", "source_row", "row_data")

_SIMPLE_ESCAPES = {"b": b"\b", "f": b"\f", "n": b"\n", "r": b"\r", "t": b"\t", "v": b"\v", "\\": b"\\"}
_OCTAL, _HEX = "01234567", "0123456789abcdefABCDEF"


class UnhandledEscape(ValueError):  # noqa: N818  (named for what it found)
    pass


def unescape(field: str) -> str | None:
    """One field of PostgreSQL's COPY text format: \\N alone is NULL; \\b \\f \\n \\r \\t \\v and \\\\ are those
    characters; \\ and one to three octal digits, or \\x and one or two hex digits, is a byte of the UTF-8 text. Any
    other escape raises UnhandledEscape: COPY would read it as the character itself, but a seed file that relied on
    that would be one we have not looked at."""
    if field == "\\N":
        return None
    if "\\" not in field:
        return field
    out = bytearray()
    i = 0
    while i < len(field):
        char = field[i]
        if char != "\\":
            out += char.encode("utf-8")
            i += 1
            continue
        escape = field[i + 1 : i + 2]
        if escape in _SIMPLE_ESCAPES:
            out += _SIMPLE_ESCAPES[escape]
            i += 2
        elif escape and escape in _OCTAL:
            digits = _run(field, i + 1, _OCTAL, 3)
            out.append(int(digits, 8) & 0xFF)
            i += 1 + len(digits)
        elif escape == "x" and _run(field, i + 2, _HEX, 2):
            digits = _run(field, i + 2, _HEX, 2)
            out.append(int(digits, 16))
            i += 2 + len(digits)
        else:
            shown = "\\" + escape  # no backslash inside the f-string itself: Python 3.11 refuses it there
            raise UnhandledEscape(f"COPY escape {shown!r} at character {i} is not handled")
    return out.decode("utf-8")


def _run(text: str, start: int, allowed: str, most: int) -> str:
    end = start
    while end < len(text) and end - start < most and text[end] in allowed:
        end += 1
    return text[start:end]


def row_values(row_data: str) -> dict[str, str | None]:
    """row_data as `row_data ->> key` reads each key: a string as itself, JSON null as None. Anything else raises:
    reading a number or a boolean the way PostgreSQL prints it is not needed for this seed (A20 covers the API)."""
    values = json.loads(row_data)
    if not isinstance(values, dict):
        raise ValueError("row_data is not a JSON object")
    for key, value in values.items():
        if value is not None and not isinstance(value, str):
            raise ValueError(f"row_data[{key!r}] is a {type(value).__name__}; this reader only handles strings")
    return values


@cache
def _load_order() -> tuple[tuple[Path, tuple[tuple[str, str, RawRow], ...]], ...]:
    """Every seed file in the order the loader runs them, term 1 then term 2, each line numbered from 1 overall."""
    files = []
    raw_id = 0
    for path in TERM_FILES[1] + TERM_FILES[2]:
        rows = []
        for line in read_copy_block(path):
            fields = line.split("\t")
            if len(fields) != len(COLUMNS):
                raise ValueError(f"{path.name}: a line has {len(fields)} fields, not {len(COLUMNS)}")
            tenant, dataset, source_file, source_row, row_data = (unescape(field) for field in fields)
            if tenant is None or dataset is None or source_file is None or source_row is None or row_data is None:
                raise ValueError(f"{path.name}: NULL in a NOT NULL column")
            raw_id += 1
            rows.append((tenant, dataset, RawRow(RowRef(source_file, int(source_row), raw_id), row_values(row_data))))
        files.append((path, tuple(rows)))
    return tuple(files)


def raw_rows(terms: Iterable[int] = (1,)) -> dict[tuple[str, str], list[RawRow]]:
    """The raw rows of the given terms' seed files by (tenant, dataset), sorted as the checks need them."""
    wanted = {path for term in terms for path in TERM_FILES[term]}
    grouped: dict[tuple[str, str], list[RawRow]] = defaultdict(list)
    for path, rows in _load_order():
        if path in wanted:
            for tenant, dataset, row in rows:
                grouped[(tenant, dataset)].append(row)
    for rows_of_dataset in grouped.values():
        rows_of_dataset.sort(key=lambda row: row.ref)
    return dict(grouped)
