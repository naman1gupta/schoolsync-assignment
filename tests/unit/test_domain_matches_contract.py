"""The domain's lists are openapi.yaml's lists, read from the file itself, so neither can drift from the other."""

from __future__ import annotations

import re
from enum import StrEnum

import pytest

from app.config import ROOT
from app.domain.casting import DATE_FORMATS, FALSE_WORDS, TRUE_WORDS, ColumnType
from app.domain.checks import CheckName
from app.domain.decisions import Decision
from app.domain.design import DATASET_PATTERN, Meaning
from app.domain.joins import JoinDecision, JoinKind
from app.domain.versioning import ChangeType

CONTRACT = (ROOT / "openapi.yaml").read_text(encoding="utf-8")


def enum_after(anchor: str) -> list[str]:
    """The first `enum: [...]` after the anchor (a regex), as a list."""
    match = re.search(anchor + r"[^\[]*\[([^\]]*)\]", CONTRACT)
    assert match, anchor
    return [item.strip() for item in match.group(1).split(",")]


@pytest.mark.parametrize(
    ("anchor", "enum"),
    [
        (r"\n    Meaning:\s+type: string\s+enum:", Meaning),
        (r"\n    ColumnType:\s+type: string\s+enum:", ColumnType),
        (r"\n    ChangeType:\s+type: string\s+enum:", ChangeType),
        (r"check: \{ type: string, enum:", CheckName),
        (r"kind: \{ type: string, enum:", JoinKind),
    ],
    ids=lambda value: value.__name__ if isinstance(value, type) else "",
)
def test_an_enum_lists_the_contract_values_in_order(anchor: str, enum: type[StrEnum]) -> None:
    assert [member.value for member in enum] == enum_after(anchor)


def test_both_decision_enums_match() -> None:
    found = {
        tuple(item.strip() for item in m.split(","))
        for m in re.findall(r"decision: \{ type: string, enum: \[([^\]]*)\]", CONTRACT)
    }

    assert found == {tuple(Decision), tuple(JoinDecision)}


def test_date_formats_are_the_contract_formats() -> None:
    line = re.search(r"Formats:\s*\n?\s*(.*)\(e\.g\.", CONTRACT)
    assert line

    assert tuple(re.findall(r"`([^`]+)`", line.group(1))) == DATE_FORMATS


def test_boolean_words_are_the_contract_words() -> None:
    line = re.search(r"- boolean: case-insensitive (.*)", CONTRACT)
    assert line
    true_part, false_part = line.group(1).split("→ true;")

    assert tuple(re.findall(r"`([^`]+)`", true_part)) == TRUE_WORDS
    assert tuple(re.findall(r"`([^`]+)`", false_part)) == FALSE_WORDS


def test_the_dataset_pattern_is_the_contract_pattern() -> None:
    assert f"dataset: {{ type: string, pattern: '{DATASET_PATTERN.pattern}' }}" in CONTRACT
