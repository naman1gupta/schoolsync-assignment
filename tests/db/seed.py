"""The real term 1 seed for db tests: its suggestion files, the public kit's TERM1_FIXES (read by the demo script,
scripts/demo_suggestions.py), and approving and building a seed design through the services (the job runs in the
test, tests/db/building.py)."""

from __future__ import annotations

import json
from typing import Any

from app.config import ROOT
from app.db import clean, datasets
from app.domain.design import parse_approval, parse_suggestion
from app.schemas import SuggestionResult
from app.services import suggestions
from scripts.demo_suggestions import term1_fixes
from tests.db.building import Service

SEED_DESIGNS = sorted(path.stem for path in (ROOT / "suggestions" / "term_1").glob("*.json"))
TENANTS = ("green_valley", "sunrise")


def seed_design(stem: str) -> tuple[str, dict[str, Any]]:
    """(tenant, suggestion body) of a term 1 seed suggestion file such as green_valley_exam_marks."""
    tenant = next(t for t in TENANTS if stem.startswith(f"{t}_"))
    design = json.loads((ROOT / "suggestions" / "term_1" / f"{stem}.json").read_text(encoding="utf-8"))
    return tenant, {"dataset": stem.removeprefix(f"{tenant}_"), "columns": design["columns"]}


def approve_with_fixes(seeded: Service, stem: str) -> tuple[str, str, int, SuggestionResult]:
    """Suggest a seed design and, if a person is needed, approve it with TERM1_FIXES. (tenant, dataset, version,
    result)."""
    tenant, body = seed_design(stem)
    dataset = body["dataset"]
    result = suggestions.create(seeded.pool, tenant, parse_suggestion(body, tenant))
    if result.decision != "approved":
        approval = {"approved_by": "tests", "columns": term1_fixes().get((tenant, dataset), [])}
        result = suggestions.approve(seeded.pool, tenant, result.suggestion_id, parse_approval(approval))
    assert result.decision == "approved", result.checks
    assert result.version is not None
    return tenant, dataset, result.version, result


def built(seeded: Service, stem: str) -> tuple[str, str, int]:
    """A seed design approved with TERM1_FIXES and built (once per module). (tenant, dataset, version)."""
    tenant, dataset, version, _result = approve_with_fixes(seeded, stem)
    dataset_id = datasets.find(seeded.conn, tenant, dataset)
    assert dataset_id is not None
    if not clean.is_built(seeded.conn, tenant, dataset_id, version):
        seeded.build(dataset, version, tenant)
    return tenant, dataset, version
