"""Response models, mirroring openapi.yaml. They grow with each endpoint.

A response is serialized through its model, which emits exactly the fields declared here, so a body can't carry a key
the contract doesn't define (the exact-shape rule). tests/api checks every response against openapi.yaml as well.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

ChangeType = Literal["first_version", "column_added", "column_removed", "column_renamed", "type_widened", "other"]
CheckName = Literal[
    "column_exists",
    "type_cast",
    "leading_zeros",
    "date_ambiguous",
    "not_empty",
    "id_present",
    "id_not_empty",
    "id_unique",
]
DecisionName = Literal["approved", "needs_review", "rejected"]


class Health(BaseModel):
    status: Literal["ok"]


class VersionSummary(BaseModel):
    version: int
    change_type: ChangeType
    created_at: datetime


class VersionList(BaseModel):
    dataset: str
    versions: list[VersionSummary]


class VersionDetail(BaseModel):
    """openapi.yaml VersionDetail, plus `changes`: what the version changed, in words (an additive field)."""

    dataset: str
    version: int
    change_type: ChangeType
    columns: list[dict[str, Any]]  # openapi.yaml Column objects, made by app.domain.design.column_json
    created_at: datetime
    changes: str | None


class SampleRow(BaseModel):
    """One of a check's sample_rows: where the row came from, and nothing else (never the raw id)."""

    source_file: str
    source_row: int


class CheckResultOut(BaseModel):
    """openapi.yaml CheckResult: exactly these seven fields."""

    check: CheckName
    column: str | None
    passed: bool
    checked: int
    failed: int
    failure_rate: float
    sample_rows: list[SampleRow]


class SuggestionResult(BaseModel):
    """openapi.yaml SuggestionResult."""

    suggestion_id: str
    dataset: str
    decision: DecisionName
    version: int | None
    change_type: ChangeType | None
    checks: list[CheckResultOut]


class FailureItem(BaseModel):
    """One failing value. `value` is the raw value as received, or null when the row has none; for id_not_empty and
    id_unique it is the row's ID values as a JSON array."""

    check: CheckName
    column: str | None
    source_file: str
    source_row: int
    value: str | None


class FailureCounts(BaseModel):
    """One check of the run that failed: how many values failed, how many were stored (at most
    FAILURES_STORED_PER_CHECK), and whether that limit left some out (A1). A not_empty check on a column that never
    appears stores none and is not capped: column_exists says why every row is empty (A34)."""

    check: CheckName
    column: str | None
    failed: int
    stored: int
    capped: bool


class FailuresPage(BaseModel):
    """GET .../suggestions/{id}/failures: a page of one check run's failing values (an additive endpoint). `checks`
    counts every failing check of the run that the filters select, on every page."""

    suggestion_id: str
    run: int
    checks: list[FailureCounts]
    items: list[FailureItem]
    next_cursor: str | None


class ActiveVersion(BaseModel):
    """POST .../activate and .../rollback (bonus): exactly the contract's two keys."""

    dataset: str
    active_version: int


class BuildStarted(BaseModel):
    """POST .../builds: 202 at once; the job runs in the background."""

    job_id: str


class JobOut(BaseModel):
    """GET /jobs/{job_id}. `error` is always present (null unless failed); the counts are null until it succeeds."""

    job_id: str
    dataset: str
    version: int
    status: Literal["queued", "running", "succeeded", "failed"]
    rows_received: int | None
    rows_loaded: int | None
    rows_rejected: int | None
    error: str | None


class RejectedItem(BaseModel):
    """One rejected value: `column` is the source column name, `value` the raw value as received; both are null for
    duplicate_id (A15)."""

    source_file: str
    source_row: int
    column: str | None
    value: str | None
    reason: Literal["cannot_convert", "empty_not_allowed", "duplicate_id"]


class RejectedPage(BaseModel):
    dataset: str
    version: int
    items: list[RejectedItem]
    next_cursor: str | None


class JoinCheckOut(BaseModel):
    """POST /joins/check: exactly the contract's eight keys. Evidence (example values) goes to the log only."""

    left_rows: int
    right_rows: int
    left_unique: bool
    right_unique: bool
    match_rate: float
    kind: Literal["one_to_one", "many_to_one", "one_to_many", "many_to_many"]
    double_counts: bool
    decision: Literal["safe", "unsafe"]
