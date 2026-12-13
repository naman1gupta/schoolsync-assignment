"""Suggestions: check a design against the dataset's raw rows, decide, and save a version when it is approved.

POST /suggestions (create):
    1. Parse the body: 422 if it breaks a rule (app.domain.design). The tenancy middleware already answered 401/404.
    2. Run the checks over the streamed raw rows (run_checks_on_rows). This is the slow part, so it holds no lock and
       writes nothing: one read-only SELECT. 404 if the dataset has no raw rows.
    3. One short write transaction, under the dataset lock: diff against the latest version AS SEEN UNDER THE LOCK,
       decide, insert the suggestion as run 1 with its failures (COPY), and save the version if approved.
    Two suggestions for one dataset at the same moment therefore each compare with their true predecessor, and
    version numbers are never skipped or repeated.

POST /suggestions/{id}/approve (approve): 404 unknown suggestion, then 409 already approved, then 422 bad overrides.
The checks run again on the merged design, again with no transaction holding locks. A failing data check answers 409
with the new result and saves nothing. Otherwise one transaction locks the suggestion row, then the dataset, re-diffs,
saves the version and records the approval as the next run.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

import psycopg
from psycopg_pool import ConnectionPool

from app.db import check_failures, datasets, raw_records, suggestions, versions
from app.db.raw_records import StreamStats
from app.domain.checks import DEFAULT_STORE_LIMIT, CheckResult, Failure, run_checks
from app.domain.cursors import FailuresCursor, InvalidCursor, decode_failures_cursor, encode_cursor
from app.domain.decisions import Decision, approval_blockers, approved_changes, decide, review_reasons
from app.domain.design import Approval, Column, InvalidDesign, Suggestion, apply_overrides, storable
from app.domain.versioning import Change, design_hash, diff
from app.schemas import FailureCounts, FailureItem, FailuresPage, SuggestionResult
from app.services.errors import ServiceError, invalid_cursor, invalid_design, not_found

logger = logging.getLogger("schoolsync.suggestions")

_T = TypeVar("_T")


# -- checking ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CheckRun:
    """The checks' results over the raw rows, every failing value, and what it cost."""

    results: tuple[CheckResult, ...]
    failures: list[Failure]
    rows: int
    fetch_ms: float  # waiting for the database: the query and its fetches
    checks_ms: float  # everything else: turning rows into RawRows and running the checks


def run_checks_on_rows(
    pool: ConnectionPool, tenant: str, dataset: str, columns: Sequence[Column], store_limit: int
) -> CheckRun:
    """Stream the dataset's raw rows through run_checks, in one read-only transaction: it takes no lock but the
    ACCESS SHARE every SELECT takes, and writes nothing. Failures are kept in memory until the write transaction
    stores them: one small object per failing value, at most `store_limit` per check (A1)."""
    stats = StreamStats()
    failures: list[Failure] = []
    started = time.perf_counter()
    with pool.connection() as conn, conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        rows = raw_records.stream_rows(conn, tenant, dataset, [column.source_name for column in columns], stats)
        results = run_checks(columns, rows, failures.append, store_limit)
    elapsed_ms = (time.perf_counter() - started) * 1000
    fetch_ms = stats.fetch_s * 1000
    return CheckRun(results, failures, stats.rows, round(fetch_ms, 1), round(elapsed_ms - fetch_ms, 1))


def checks_json(results: Sequence[CheckResult]) -> list[dict[str, Any]]:
    """The results as openapi.yaml CheckResult objects: exactly seven keys, and sample_rows without the raw id. This is
    what is stored, and what every response shows."""
    return [
        {
            "check": result.check.value,
            "column": result.column,
            "passed": result.passed,
            "checked": result.checked,
            "failed": result.failed,
            "failure_rate": result.failure_rate,
            "sample_rows": [
                {"source_file": ref.source_file, "source_row": ref.source_row} for ref in result.sample_rows
            ],
        }
        for result in results
    ]


# -- saving -----------------------------------------------------------------------------------------------------


def _save_version(
    conn: psycopg.Connection,
    tenant: str,
    dataset_id: int,
    latest: versions.SavedVersion | None,
    change: Change,
    columns: Sequence[Column],
    suggestion_id: uuid.UUID,
    approved_by: str | None,
    changes: str,
) -> int:
    """Save `columns` as the dataset's next version and return its number; or, when the design is identical to the
    latest version, return that version's number and save nothing (brief rule 8). The caller holds the dataset lock,
    and `latest` and `change` were worked out under it. `changes` is the version's sentence on what changed: the
    change's summary, plus who approved it and what they accepted when a person did."""
    if change.change_type is None:
        if latest is None:  # diff() calls only a design with an earlier version identical
            raise RuntimeError("an identical design needs a latest version")
        return latest.version
    number = 1 if latest is None else latest.version + 1
    versions.insert(
        conn,
        tenant,
        dataset_id,
        version=number,
        change_type=change.change_type.value,
        columns=columns,
        design_hash=design_hash(columns),
        changes=changes,
        suggestion_id=suggestion_id,
        approved_by=approved_by,
    )
    return number


def _parsed(parse: Callable[[], _T], code: str, what: str) -> _T:
    try:
        return parse()
    except InvalidDesign as error:
        raise invalid_design(error, code, what) from None


def create(
    pool: ConnectionPool, tenant: str, suggestion: Suggestion, *, store_limit: int = DEFAULT_STORE_LIMIT
) -> SuggestionResult:
    """POST /suggestions, with the body already parsed (app.domain.design.parse_suggestion). 201 for every decision;
    the route sets the status. store_limit: FAILURES_STORED_PER_CHECK."""
    run = run_checks_on_rows(pool, tenant, suggestion.dataset, suggestion.columns, store_limit)
    if run.rows == 0:
        raise not_found(
            f"This school group has no raw rows for dataset {suggestion.dataset!r}. "
            "Check the name, or load the dataset's rows first."
        )
    checks = checks_json(run.results)

    started = time.perf_counter()
    with pool.connection() as conn, conn.transaction():
        dataset_id = datasets.get_or_create(conn, tenant, suggestion.dataset)
        datasets.lock(conn, dataset_id)
        latest = versions.latest(conn, tenant, dataset_id)
        change = diff(latest.columns if latest else None, suggestion.columns)
        decision = decide(run.results, change)
        reasons = review_reasons(run.results, change)
        change_type = None if change.change_type is None else change.change_type.value
        suggestion_id = suggestions.insert(
            conn,
            tenant,
            dataset_id,
            decision=decision.value,
            columns=suggestion.columns,
            checks=checks,
            change_type=change_type,
            review_reasons=reasons,
        )
        check_failures.copy_failures(conn, tenant, suggestion_id, 1, run.failures)
        check_failures.save_counts(conn, tenant, suggestion_id, 1, run.results)
        version = None
        if decision is Decision.APPROVED:
            version = _save_version(
                conn, tenant, dataset_id, latest, change, suggestion.columns, suggestion_id, None, change.summary
            )
            suggestions.set_version(conn, tenant, suggestion_id, version)
    save_ms = round((time.perf_counter() - started) * 1000, 1)

    logger.info(
        "suggestion checked",
        extra={
            "fields": {
                "suggestion_id": str(suggestion_id),
                "dataset": suggestion.dataset,
                "decision": decision.value,
                "change_type": change_type,
                "version": version,
                "review_reasons": list(reasons),
                "rows": run.rows,
                "failures": len(run.failures),
                "fetch_ms": run.fetch_ms,
                "checks_ms": run.checks_ms,
                "save_ms": save_ms,
            }
        },
    )
    return SuggestionResult.model_validate(
        {
            "suggestion_id": str(suggestion_id),
            "dataset": suggestion.dataset,
            "decision": decision.value,
            "version": version,
            "change_type": change_type,
            "checks": checks,
        }
    )


# -- reading ----------------------------------------------------------------------------------------------------


def _unknown_suggestion() -> ServiceError:
    """The same 404 for an id that is not a UUID, one that doesn't exist, and another school group's."""
    return not_found("There is no suggestion with this id. Check the id the POST /suggestions response gave.")


def _suggestion_id(text: str) -> uuid.UUID:
    try:
        return uuid.UUID(text)
    except ValueError:
        raise _unknown_suggestion() from None


def _result(record: suggestions.SuggestionRecord) -> SuggestionResult:
    return SuggestionResult.model_validate(
        {
            "suggestion_id": str(record.suggestion_id),
            "dataset": record.dataset,
            "decision": record.decision,
            "version": record.version,
            "change_type": record.change_type,
            "checks": record.checks,
        }
    )


def get(pool: ConnectionPool, tenant: str, suggestion_id: str) -> SuggestionResult:
    """GET /suggestions/{id}: the suggestion and its latest run's result."""
    sid = _suggestion_id(suggestion_id)
    with pool.connection() as conn:
        record = suggestions.get(conn, tenant, sid)
    if record is None:
        raise _unknown_suggestion()
    return _result(record)


def failures(
    pool: ConnectionPool,
    tenant: str,
    suggestion_id: str,
    *,
    check: str | None,
    column: str | None,
    limit: int,
    cursor: str | None,
) -> FailuresPage:
    """GET /suggestions/{id}/failures: one check run's failing values, page by page (an additive endpoint).

    Without a cursor, the latest run from its first item; with one, the run the cursor pins, from just after its item.
    One extra item is read to know whether another page follows, so next_cursor is null on the last page."""
    sid = _suggestion_id(suggestion_id)
    if column is not None and not storable(column):
        raise ServiceError(
            "invalid_request",
            "column must not contain NUL (U+0000) or an unpaired surrogate. Send a source column name.",
            extra={"errors": [{"path": "query.column", "message": "not a storable string"}]},
        )
    after = None
    if cursor is not None:
        try:
            after = decode_failures_cursor(cursor)
        except InvalidCursor as error:
            raise invalid_cursor(str(error)) from None
        if after.suggestion_id != str(sid):
            raise invalid_cursor("it was made for another suggestion")
    with pool.connection() as conn:
        record = suggestions.get(conn, tenant, sid)
        if record is None:
            raise _unknown_suggestion()
        if after is not None and after.run > record.run:
            raise invalid_cursor("it names a check run this suggestion doesn't have")
        run = after.run if after is not None else record.run
        items = check_failures.page(conn, tenant, sid, run, check=check, column=column, after=after, limit=limit + 1)
        counted = check_failures.counts(conn, tenant, sid, run, check=check, column=column)
    more, items = len(items) > limit, items[:limit]
    next_cursor = None
    if more:
        last = items[-1]
        next_cursor = encode_cursor(
            FailuresCursor(str(sid), run, last.check_index, last.source_file, last.source_row, last.raw_id)
        )
    return FailuresPage(
        suggestion_id=str(sid),
        run=run,
        checks=[
            FailureCounts(check=c.check, column=c.column, failed=c.failed, stored=c.stored, capped=c.capped)
            for c in counted
        ],
        items=[
            FailureItem(
                check=item.check,
                column=item.column,
                source_file=item.source_file,
                source_row=item.source_row,
                value=item.value,
            )
            for item in items
        ],
        next_cursor=next_cursor,
    )


# -- approving --------------------------------------------------------------------------------------------------


def _already_approved(version: int | None) -> ServiceError:
    return ServiceError(
        "already_approved",
        f"This suggestion is already approved and saved as version {version}. "
        "To change the design, send a new suggestion.",
    )


def _approvable(pool: ConnectionPool, tenant: str, suggestion_id: str) -> suggestions.SuggestionRecord:
    sid = _suggestion_id(suggestion_id)
    with pool.connection() as conn:
        record = suggestions.get(conn, tenant, sid)
    if record is None:
        raise _unknown_suggestion()
    if record.decision == Decision.APPROVED:
        raise _already_approved(record.version)
    return record


def check_approvable(pool: ConnectionPool, tenant: str, suggestion_id: str) -> None:
    """404 for an unknown suggestion, then 409 if it is already approved. The route calls this before it parses the
    body, so approve answers in its documented order (404, 409, then 422); approve() checks both again."""
    _approvable(pool, tenant, suggestion_id)


def approve(
    pool: ConnectionPool,
    tenant: str,
    suggestion_id: str,
    approval: Approval,
    *,
    store_limit: int = DEFAULT_STORE_LIMIT,
) -> SuggestionResult:
    """POST /suggestions/{id}/approve, with the body already parsed (app.domain.design.parse_approval). The
    overrides are checked here, against the suggestion. `store_limit`: FAILURES_STORED_PER_CHECK."""
    record = _approvable(pool, tenant, suggestion_id)
    sid = record.suggestion_id
    columns = _parsed(lambda: apply_overrides(record.columns, approval.overrides), "invalid_approval", "approval")

    run = run_checks_on_rows(pool, tenant, record.dataset, columns, store_limit)
    checks = checks_json(run.results)
    blockers = approval_blockers(run.results)
    if blockers:
        raise _blocked(pool, tenant, record, columns, run, checks, blockers, approval.approved_by)

    with pool.connection() as conn, conn.transaction():
        # Lock order, always: this suggestion's row first, then the dataset lock. POST /suggestions takes only the
        # dataset lock (the row it writes is new), and no code takes them the other way round, so two requests can
        # never each hold what the other waits for.
        current = suggestions.get_for_update(conn, tenant, sid)
        if current is None:  # suggestions are never deleted
            raise _unknown_suggestion()
        if current.decision == Decision.APPROVED:
            raise _already_approved(current.version)
        if (current.decision, current.run) != (record.decision, record.run):
            raise ServiceError(
                "suggestion_changed",
                "The suggestion changed while its checks ran again. Read it again, then approve it again.",
            )
        datasets.lock(conn, current.dataset_id)
        latest = versions.latest(conn, tenant, current.dataset_id)
        change = diff(latest.columns if latest else None, columns)
        accepted = review_reasons(run.results, change)  # the data checks pass, so what remains is the person's call
        changes = approved_changes(change, accepted, approval.approved_by)
        version = _save_version(
            conn, tenant, current.dataset_id, latest, change, columns, sid, approval.approved_by, changes
        )
        change_type = None if change.change_type is None else change.change_type.value
        next_run = current.run + 1
        suggestions.mark_approved(
            conn,
            tenant,
            sid,
            run=next_run,
            columns=columns,
            checks=checks,
            change_type=change_type,
            version=version,
            approved_by=approval.approved_by,
            accepted=accepted,
        )
        check_failures.copy_failures(conn, tenant, sid, next_run, run.failures)
        check_failures.save_counts(conn, tenant, sid, next_run, run.results)

    logger.info(
        "suggestion approved",
        extra={
            "fields": {
                "suggestion_id": str(sid),
                "dataset": record.dataset,
                "version": version,
                "change_type": change_type,
                "run": next_run,
                "approved_by": approval.approved_by,
                "accepted": list(accepted),
            }
        },
    )
    return SuggestionResult.model_validate(
        {
            "suggestion_id": str(sid),
            "dataset": record.dataset,
            "decision": Decision.APPROVED.value,
            "version": version,
            "change_type": change_type,
            "checks": checks,
        }
    )


def _blocked(
    pool: ConnectionPool,
    tenant: str,
    record: suggestions.SuggestionRecord,
    columns: Sequence[Column],
    run: CheckRun,
    checks: list[dict[str, Any]],
    blockers: Sequence[CheckResult],
    approved_by: str | None,
) -> ServiceError:
    """The 409 for an approval whose data checks still fail. Its `result` is what the checks say now; nothing is saved.
    The change is worked out against the latest version for the record only, without the lock: nothing acts on it."""
    with pool.connection() as conn:
        latest = versions.latest(conn, tenant, record.dataset_id)
    change = diff(latest.columns if latest else None, columns)
    failing = [
        f"{result.check.value} on {result.column}" if result.column else result.check.value for result in blockers
    ]
    logger.info(
        "approval refused",
        extra={
            "fields": {
                "suggestion_id": str(record.suggestion_id),
                "dataset": record.dataset,
                "approved_by": approved_by,
                "failing_checks": failing,
            }
        },
    )
    result = SuggestionResult.model_validate(
        {
            "suggestion_id": str(record.suggestion_id),
            "dataset": record.dataset,
            "decision": decide(run.results, change).value,
            "version": None,
            "change_type": None if change.change_type is None else change.change_type.value,
            "checks": checks,
        }
    )
    return ServiceError(
        "approval_blocked",
        f"These data checks must pass before the suggestion can be approved: {', '.join(failing)}. "
        "Change the overrides (or fix the data), then approve again. Nothing was saved.",
        extra={"result": result.model_dump(mode="json")},
    )
