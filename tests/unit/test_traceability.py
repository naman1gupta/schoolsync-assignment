"""docs/traceability.md and docs/assumptions.md stay true: every row is done, and every test either names exists."""

from __future__ import annotations

import ast
import functools
import re
from pathlib import Path

from app.config import ROOT

REFERENCE = re.compile(r"`(tests/[\w/]+\.py)(?:::(\w+))?`|`::(\w+)`")


@functools.cache
def _defined(path: Path) -> frozenset[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return frozenset(
        node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
    )


def test_every_named_test_exists() -> None:
    missing = []
    for line in (ROOT / "docs" / "traceability.md").read_text(encoding="utf-8").splitlines():
        if not line.startswith("| **") or line.rsplit(" | ", 1)[-1].startswith("planned"):
            continue
        current: str | None = None
        for match in REFERENCE.finditer(line):
            current = match.group(1) or current
            name = match.group(2) if match.group(1) else match.group(3)
            if current is None:
                continue
            path = ROOT / current
            if not path.exists():
                missing.append(current)
            elif name is not None and name not in _defined(path):
                missing.append(f"{current}::{name}")

    assert missing == []


def _missing(text: str) -> list[str]:
    """The tests `text` names that don't exist. A bare `::name` belongs to the file named last before it."""
    missing = []
    current: str | None = None
    for match in REFERENCE.finditer(text):
        current = match.group(1) or current
        name = match.group(2) if match.group(1) else match.group(3)
        if current is None:
            missing.append(f"::{name} names no file")
            continue
        path = ROOT / current
        if not path.exists():
            missing.append(current)
        elif name is not None and name not in _defined(path):
            missing.append(f"{current}::{name}")
    return missing


def test_every_test_named_in_the_assumptions_exists() -> None:
    text = (ROOT / "docs" / "assumptions.md").read_text(encoding="utf-8")
    readings = re.split(r"^### ", text, flags=re.MULTILINE)[1:]

    assert len(readings) >= 42
    assert [(reading.split(".")[0], missing) for reading in readings if (missing := _missing(reading))] == []
    assert [reading.split(".")[0] for reading in readings if not REFERENCE.search(reading)] == []


def test_every_row_is_done_and_names_a_test() -> None:
    rows = [
        line
        for line in (ROOT / "docs" / "traceability.md").read_text(encoding="utf-8").splitlines()
        if line.startswith("| **")
    ]

    assert len(rows) >= 44
    assert [row.split("**")[1] for row in rows if not row.rsplit(" | ", 1)[-1].startswith("done")] == []
    assert [row.split("**")[1] for row in rows if "`tests/" not in row] == []
