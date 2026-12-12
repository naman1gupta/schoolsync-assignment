"""The suggestion files, parsed, and the approvals a person makes for them in the public kit."""

from __future__ import annotations

import json
from typing import Any

from app.config import ROOT
from app.domain.design import Column, apply_overrides, parse_approval, parse_suggestion

# Copied from tests/public/conftest.py (TERM1_FIXES), which we may neither import nor change.
TERM1_FIXES: dict[tuple[str, str], list[dict[str, Any]]] = {
    ("green_valley", "students"): [
        {"source_name": "Roll_No", "type": "text"},
        {"source_name": "Section", "part_of_id": True},
    ],
    ("green_valley", "exam_marks"): [
        {"source_name": "Marks", "empty_values": ["AB"]},
        {"source_name": "Subject", "part_of_id": True},
        {"source_name": "Exam", "part_of_id": True},
    ],
    ("sunrise", "classes"): [{"source_name": "Std", "type": "text"}],
    ("sunrise", "exam_marks"): [{"source_name": "Score", "can_be_empty": True}],
}


def suggested(term: int, tenant: str, dataset: str) -> tuple[Column, ...]:
    """The columns of suggestions/term_<term>/<tenant>_<dataset>.json."""
    path = ROOT / "suggestions" / f"term_{term}" / f"{tenant}_{dataset}.json"
    return parse_suggestion(json.loads(path.read_text(encoding="utf-8")), tenant).columns


def fixed(tenant: str, dataset: str) -> tuple[Column, ...]:
    """The term 1 suggestion with the public kit's approval applied (the suggestion itself if it needs none)."""
    approval = parse_approval({"approved_by": "tests", "columns": TERM1_FIXES.get((tenant, dataset), [])})
    return apply_overrides(suggested(1, tenant, dataset), approval.overrides)
