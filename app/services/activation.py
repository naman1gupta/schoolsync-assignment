"""Activate and roll back (the bonus: decision 12, A2, A18, A19).

"The version readers see" is the active version or, when nothing is active, the default (the highest built version).

activate(version), until ACTIVATION_TIMEOUT_S runs out (then a 503 that asks for a retry):
1. A no-op 200 if the version is already active.
2. The first activation of a dataset, when readers see another version, first pins that version: under the dataset
   lock it becomes active, as the base of the stack (`base` in activation_log). Readers see no difference, and no
   build can move them while this activation builds and checks; rolling back the first activation returns to it.
   If readers see nothing (nothing built), or already see this version, there is no base and nothing to compare.
3. A fresh build: a completed build whose raw fingerprint (count and max id of the dataset's raw rows) still matches.
   Otherwise wait for the version's queued or running build, or queue one; if that build fails, 409 build_failed.
4. Outside the dataset lock: compare the candidate's build with the active version's live build (A2).
5. Under the dataset lock, in one short transaction: confirm that what readers see and both builds are still the ones
   compared, then switch (the pointer, the stack and the view). If anything changed, go back to 1.

rollback(version): under the lock, 409 not_active unless `version` is active, 409 nothing_to_roll_back unless an
entry (an activation, or the base) lies below it; otherwise pop it, and the one below is active again (no comparison:
readers saw it before, A19).

Every switch also recreates clean.d{id}_current, so SQL consumers move with the API's readers.
"""

from __future__ import annotations

import logging
import random
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final, TypeVar

import psycopg
from psycopg import errors
from psycopg_pool import ConnectionPool

from app.api.errors import Problem, not_found
from app.api.schemas import ActiveVersion
from app.config import Settings
from app.db import activation, clean, datasets, jobs, versions
from app.db.activation import BuildRecord, LostRow, Totals
from app.db.builds import live_tables
from app.db.jobs import Job
from app.domain.activation import compared_meanings, compares_students
from app.domain.design import Column, is_dataset_name

logger = logging.getLogger("schoolsync.activation")

RETRY_AFTER_S: Final = 5

T = TypeVar("T")


@dataclass(frozen=True)
class _Target:
    dataset: str
    dataset_id: int
    version: int
    columns: tuple[Column, ...]


@dataclass(frozen=True)
class _Compared:
    """What the A2 comparison read: the switch goes ahead only if all three are unchanged under the lock."""

    active: int | None
    active_build: BuildRecord | None
    candidate_build: BuildRecord


def _target(pool: ConnectionPool, tenant: str, dataset: str, version: int) -> _Target:
    """The saved version to activate or roll back; 404 if the dataset or the version doesn't exist."""
    if is_dataset_name(dataset):
        with pool.connection() as conn:
            dataset_id = datasets.find(conn, tenant, dataset)
            saved = None if dataset_id is None else versions.get(conn, tenant, dataset_id, version)
        if dataset_id is not None and saved is not None:
            return _Target(dataset, dataset_id, saved.version, tuple(saved.columns))
    raise not_found(
        f"Dataset {dataset!r} has no version {version}. "
        f"GET /v1/tenants/{tenant}/datasets/{dataset}/versions lists the versions it has."
    )


# -- activate ----------------------------------------------------------------------------------------------------


def activate(pool: ConnectionPool, tenant: str, dataset: str, version: int, settings: Settings) -> ActiveVersion:
    target = _target(pool, tenant, dataset, version)
    deadline = time.monotonic() + settings.activation_timeout_s
    while True:
        with pool.connection() as conn:
            active = activation.active_version(conn, tenant, target.dataset_id)
            seen = active if active is not None else clean.default_version(conn, tenant, target.dataset_id)
        if active == target.version:
            return ActiveVersion(dataset=dataset, active_version=active)
        if active is None and seen is not None and seen != target.version:
            _pin(pool, tenant, target, seen, deadline, settings)
            _in_time(deadline)
            continue  # now an ordinary activation, against the pinned version
        candidate = _fresh_build(pool, tenant, target, deadline, settings)
        compared = _compare(pool, tenant, target, active, candidate)
        if _switch(pool, tenant, target, compared, deadline, settings):
            logger.info(
                "version activated",
                extra={"fields": {"dataset": dataset, "version": target.version, "previous": active}},
            )
            return ActiveVersion(dataset=dataset, active_version=target.version)
        logger.info("activation saw a change under the lock; checking again", extra={"fields": {"dataset": dataset}})
        _in_time(deadline)


def _in_time(deadline: float) -> None:
    """Before another round: every round may find something changed again, so the deadline bounds the rounds too."""
    if time.monotonic() >= deadline:
        raise _timeout("The dataset kept changing while it was checked (other activations or builds).", None)


def _fresh_build(
    pool: ConnectionPool, tenant: str, target: _Target, deadline: float, settings: Settings
) -> BuildRecord:
    """A completed build of the version that read the raw rows as they are now, building one if needed (A18)."""
    while True:
        with pool.connection() as conn:
            build = activation.build_of(conn, tenant, target.dataset_id, target.version)
            raw = activation.raw_fingerprint(conn, tenant, target.dataset)
            if build is not None and (build.raw_count, build.raw_max_id) == raw:
                return build
            job_id = jobs.pending(conn, tenant, target.dataset_id, target.version)
            if job_id is None:
                job_id = jobs.create(conn, tenant, target.dataset_id, target.version)
                reason = "never built" if build is None else "raw rows changed since its build"
                logger.info(
                    "activation queued a build",
                    extra={
                        "fields": {
                            "dataset": target.dataset,
                            "version": target.version,
                            "job": str(job_id),
                            "reason": reason,
                        }
                    },
                )
        job = _wait(pool, tenant, job_id, deadline, settings)
        if job.status == "failed":
            raise Problem(
                "build_failed",
                f"Version {target.version} of dataset {target.dataset!r} has to be built before it can be activated, "
                f"and its build failed (job {job.job_id}): {job.error} Fix the cause, then activate again.",
                extra={"job_id": str(job.job_id), "error": job.error},
            )
        # Succeeded: go round, because raw rows may have arrived while it ran.


def _wait(pool: ConnectionPool, tenant: str, job_id: uuid.UUID, deadline: float, settings: Settings) -> Job:
    while True:
        with pool.connection() as conn:
            job = jobs.get(conn, tenant, job_id)
        if job is None:  # jobs are never deleted
            raise RuntimeError(f"job {job_id} disappeared")
        if job.status in ("succeeded", "failed"):
            return job
        left = deadline - time.monotonic()
        if left <= 0:
            raise _timeout(f"Its build (job {job_id}) is still running.", job_id)
        time.sleep(min(settings.job_poll_s, left))


def _timeout(why: str, job_id: uuid.UUID | None) -> Problem:
    return Problem(
        "activation_timeout",
        f"The version isn't active yet: {why} Send the same request again in a few seconds; the build keeps running, "
        "and a retry switches once it is done.",
        headers={"Retry-After": str(RETRY_AFTER_S)},
        extra={"job_id": None if job_id is None else str(job_id)},
    )


def _pin(pool: ConnectionPool, tenant: str, target: _Target, seen: int, deadline: float, settings: Settings) -> None:
    """The first activation: make the version readers see by default active, as the stack's base, unless something
    changed meanwhile (the caller looks again either way). It stays if the activation is then refused or times out:
    readers keep what they saw, where unpinning would hand them the highest built version, maybe the refused one."""

    def pin(conn: psycopg.Connection) -> None:
        if activation.active_version(conn, tenant, target.dataset_id) is not None:
            return
        if clean.default_version(conn, tenant, target.dataset_id) != seen:
            return
        saved = versions.get(conn, tenant, target.dataset_id, seen)
        if saved is None:  # schema_versions is append-only
            raise RuntimeError("a saved version disappeared")
        activation.push(conn, tenant, target.dataset_id, seen, base=True)
        activation.replace_view(conn, target.dataset_id, seen, saved.columns)
        logger.info(
            "first activation: the version readers see is the base",
            extra={"fields": {"dataset": target.dataset, "version": target.version, "base": seen}},
        )

    _under_lock(pool, target, deadline, settings, pin)


def _compare(
    pool: ConnectionPool, tenant: str, target: _Target, active: int | None, candidate: BuildRecord
) -> _Compared:
    """A2, outside the lock: 409 if a row the active version loads would be rejected, or a total would change. With
    nothing active, readers saw nothing or already see this version (else it was pinned): nothing to compare."""
    if active is None:
        return _Compared(None, None, candidate)
    active_tables = live_tables(target.dataset_id, active)
    candidate_tables = live_tables(target.dataset_id, target.version)
    with pool.connection() as conn, conn.transaction():
        # Reading the tables locks them until this transaction ends, so the builds read afterwards are the ones
        # compared: a rebuild's swap can't replace either table before then.
        activation.pair_rows(conn, active_tables, candidate_tables)
        active_build = activation.build_of(conn, tenant, target.dataset_id, active)
        candidate_build = activation.build_of(conn, tenant, target.dataset_id, target.version)
        saved_active = versions.get(conn, tenant, target.dataset_id, active)
        if active_build is None or candidate_build is None or saved_active is None:
            raise RuntimeError("a built version lost its build")  # clean_tables rows are never deleted
        count, lost = activation.lost_rows(conn, candidate_tables)
        if count:
            raise _loses_rows(target, active, count, lost)
        by_student = compares_students(saved_active.columns, target.columns)
        changed = [
            totals
            for meaning in compared_meanings(saved_active.columns, target.columns)
            if (totals := activation.totals(conn, active_tables, candidate_tables, meaning, by_student)).changed
        ]
        if changed:
            raise _changes_totals(target, active, changed)
    return _Compared(active, active_build, candidate_build)


def _loses_rows(target: _Target, active: int, count: int, lost: Sequence[LostRow]) -> Problem:
    logger.info(
        "activation refused: rows would be lost",
        extra={"fields": {"dataset": target.dataset, "version": target.version, "active": active, "rows": count}},
    )
    rows = "a row" if count == 1 else f"{count:,} rows"
    return Problem(
        "activation_loses_rows",
        f"Activating version {target.version} would drop {rows} that version {active} loads: version "
        f"{target.version} rejects {'it' if count == 1 else 'them'}. rows lists the first values it rejects. Keep "
        f"version {active} active, or change version {target.version} so those rows load.",
        extra={
            "active_version": active,
            "rows_lost": count,
            "rows": [
                {"source_file": r.source_file, "source_row": r.source_row, "column": r.column, "reason": r.reason}
                for r in lost
            ],
        },
    )


def _changes_totals(target: _Target, active: int, changed: Sequence[Totals]) -> Problem:
    first = changed[0]
    column = first.meaning.value
    if first.sum_changed:
        what = (
            f"over the {first.rows:,} rows both versions load, the total of {column} would change from "
            f"{first.active_sum} to {first.new_sum}"
        )
    else:
        students = "a student's total" if first.students_changed == 1 else f"{first.students_changed} students' totals"
        what = (
            f"the total of {column} stays {first.active_sum} over the {first.rows:,} rows both versions load, but "
            f"{students} would change"
        )
    others = [t.meaning.value for t in changed[1:]]
    more = f"; the totals of {', '.join(others)} would change too (see totals)" if others else ""
    logger.info(
        "activation refused: totals would change",
        extra={
            "fields": {
                "dataset": target.dataset,
                "version": target.version,
                "active": active,
                "columns": [t.meaning.value for t in changed],
            }
        },
    )
    return Problem(
        "activation_changes_totals",
        f"Activating version {target.version} would change what version {active} reports: {what}{more}. Keep version "
        f"{active} active, or check the meaning and type of {column} in version {target.version}.",
        extra={
            "active_version": active,
            "rows_compared": first.rows,
            "totals": [
                {
                    "column": t.meaning.value,
                    "active_sum": t.active_sum,
                    "new_sum": t.new_sum,
                    "students_changed": t.students_changed,
                    "students": [
                        {"student_id": s.student_id, "active_total": s.active_total, "new_total": s.new_total}
                        for s in t.students
                    ],
                }
                for t in changed
            ],
        },
    )


def _switch(
    pool: ConnectionPool, tenant: str, target: _Target, compared: _Compared, deadline: float, settings: Settings
) -> bool:
    """Under the lock: confirm nothing changed since the comparison, then switch. False if something did."""

    def switch(conn: psycopg.Connection) -> bool:
        if activation.active_version(conn, tenant, target.dataset_id) != compared.active:
            return False
        if compared.active is None:
            # Readers saw nothing, or this version: once it is built, it must be what they see by default. Another
            # version built meanwhile would be what they see instead, and has to be pinned and compared.
            if clean.default_version(conn, tenant, target.dataset_id) != target.version:
                return False
        elif compared.active_build != activation.build_of(conn, tenant, target.dataset_id, compared.active):
            return False
        if compared.candidate_build != activation.build_of(conn, tenant, target.dataset_id, target.version):
            return False
        activation.push(conn, tenant, target.dataset_id, target.version)
        activation.replace_view(conn, target.dataset_id, target.version, target.columns)
        return True

    return _under_lock(pool, target, deadline, settings, switch)


def _under_lock(
    pool: ConnectionPool, target: _Target, deadline: float, settings: Settings, work: Callable[[psycopg.Connection], T]
) -> T:
    """Run `work` in one transaction under the dataset lock, trying again while the lock is busy (until `deadline`,
    then a 503). A Problem raised by `work` rolls the transaction back and reaches the client."""
    attempt = 0
    while True:
        attempt += 1
        try:
            with pool.connection() as conn, conn.transaction():
                _lock(conn, target.dataset_id, settings)
                return work(conn)
        except errors.LockNotAvailable:
            _back_off(attempt, deadline)


def _lock(conn: psycopg.Connection, dataset_id: int, settings: Settings) -> None:
    """The dataset lock, and a bound on every lock this transaction waits for (the lock itself, then the view's): a
    busy dataset or a long SQL read of the view makes the switch try again, rather than queue readers behind it."""
    conn.execute("SELECT set_config('lock_timeout', %s, true)", (f"{settings.swap_lock_timeout_ms}ms",))
    datasets.lock(conn, dataset_id)


def _back_off(attempt: int, deadline: float) -> None:
    left = deadline - time.monotonic()
    if left <= 0:
        raise _timeout("The dataset stayed busy (a build swapping in, or a long read of its view).", None)
    backoff = min(0.05 * 2**attempt, 1.0) * random.uniform(0.5, 1.0)  # noqa: S311  (jitter, not security)
    time.sleep(min(backoff, left))


# -- rollback ----------------------------------------------------------------------------------------------------


def rollback(pool: ConnectionPool, tenant: str, dataset: str, version: int, settings: Settings) -> ActiveVersion:
    target = _target(pool, tenant, dataset, version)
    deadline = time.monotonic() + settings.activation_timeout_s

    def roll_back(conn: psycopg.Connection) -> int:
        active = activation.active_version(conn, tenant, target.dataset_id)
        if active != target.version:
            raise _not_active(target, active)
        entries = activation.stack(conn, tenant, target.dataset_id)
        if len(entries) < 2:
            raise Problem(
                "nothing_to_roll_back",
                f"Nothing was active or seen by readers before version {target.version} of dataset {dataset!r}, so "
                "there is nothing to roll back to. Activate another version instead.",
            )
        top, below = entries
        saved = versions.get(conn, tenant, target.dataset_id, below.version)
        if saved is None:  # schema_versions is append-only
            raise RuntimeError("a saved version disappeared")
        activation.pop(conn, tenant, target.dataset_id, top, below)
        activation.replace_view(conn, target.dataset_id, below.version, saved.columns)
        return below.version

    below = _under_lock(pool, target, deadline, settings, roll_back)
    logger.info(
        "version rolled back", extra={"fields": {"dataset": dataset, "version": target.version, "active": below}}
    )
    return ActiveVersion(dataset=dataset, active_version=below)


def _not_active(target: _Target, active: int | None) -> Problem:
    which = "no version is active" if active is None else f"version {active} is"
    return Problem(
        "not_active",
        f"Version {target.version} of dataset {target.dataset!r} is not the active version ({which}). Only the active "
        "version can be rolled back.",
        extra={"active_version": active},
    )
