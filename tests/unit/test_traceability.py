"""docs/traceability.md stays true: every test it names exists, except on rows still planned."""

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
