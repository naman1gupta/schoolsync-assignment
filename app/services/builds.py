"""Builds: start one (the API), and run one (the worker).

Running a build (run_build) for a job the worker has claimed:
1. One transaction, with the build's own work_mem and statement_timeout (SET LOCAL, from settings): read the raw rows
   once into a temp table of cast values, find the rejections, load the staging tables, index them, ANALYZE, and check
   that every row read was either loaded or rejected. The staging tables commit with it; nobody reads them.
2. The swap: one short transaction under the dataset lock (app.db.datasets.lock, the lock that saving a version and
   activating take too). It drops the live tables, renames staging to live and records the build in clean_tables.
   Readers keep reading the previous build until it commits. It waits at most SWAP_LOCK_TIMEOUT_MS for its locks
   (a long read of the live table holds one), then rolls back, backs off and tries again, SWAP_RETRIES times; after
   that the job fails with an error that says so.

Two builds of one version never overwrite each other out of order:
- The worker runs one build per (dataset, version) at a time, in the order they were asked for (app/db/jobs.py, and
  the unique index of migration 0005).
- And the swap itself refuses to replace a build whose job came later (a higher seq). With the first rule this can't
  happen; the second is there so that no change to how jobs are claimed can ever make an older build win silently.
- A worker that lost its claim (it went quiet, and the job was re-claimed) finds that out at the swap: the job's row,
  locked FOR UPDATE, no longer carries its attempt number. It drops its staging tables and leaves the job alone.

A failed job's `error` is one plain sentence that says what to do; the traceback goes to the log, with the job_id.
"""

from __future__ import annotations

import logging
import random
import threading
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Final

import psycopg
from psycopg import errors
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.api.body import parse_json
from app.api.errors import Problem, not_found
from app.api.schemas import BuildStarted, JobOut
from app.config import Settings
from app.db import activation, builds, datasets, jobs, versions
from app.db.jobs import Claim
from app.domain.design import Column, is_dataset_name, json_integer
from app.logging import job_context

logger = logging.getLogger("schoolsync.builds")

UNEXPECTED: Final = "The build failed unexpectedly. Start it again; if it fails again, report the job_id."


class BuildFailed(Exception):  # noqa: N818  (the job's outcome; its message is the job's error)
    """The build can't finish. str(error) is the job's one-sentence error."""


class ClaimLost(Exception):  # noqa: N818
    """Another worker re-claimed this job: this attempt must stop and change nothing."""


class Superseded(BuildFailed):
    """A later build of the same version is already live."""


# -- the API side -----------------------------------------------------------------------------------------------


def _unknown_version(dataset: str, version: int, tenant: str) -> Problem:
    return not_found(
        f"Dataset {dataset!r} has no version {version}. "
        f"GET /v1/tenants/{tenant}/datasets/{dataset}/versions lists the versions it has."
    )


def _version_from(body: bytes) -> int:
    """{"version": integer}. An integer is what JSON Schema calls one: 3 or 3.0, but not 3.5, "3" or true (A36)."""
    payload = parse_json(body)
    problem = None
    if not isinstance(payload, dict):
        problem = ("body", "must be a JSON object with an integer version")
    elif "version" not in payload or payload["version"] is None:
        problem = ("body.version", "is required")
    else:
        version = json_integer(payload["version"])
        if version is None:
            problem = ("body.version", "must be an integer")
        else:
            return version
    path, message = problem
    raise Problem(
        "invalid_request",
        'Send {"version": <integer>}, the version to build.',
        extra={"errors": [{"path": path, "message": message}]},
    )


def start(pool: ConnectionPool, tenant: str, dataset: str, body: bytes) -> BuildStarted:
    """POST .../builds: queue a build of a saved version. 422 for a bad body, then 404 for an unknown dataset or
    version. The job runs in the background; GET /jobs/{job_id} follows it."""
    version = _version_from(body)
    if not is_dataset_name(dataset):
        raise _unknown_version(dataset, version, tenant)
    with pool.connection() as conn:
        dataset_id = datasets.find(conn, tenant, dataset)
        if dataset_id is None or versions.get(conn, tenant, dataset_id, version) is None:
            raise _unknown_version(dataset, version, tenant)
        job_id = jobs.create(conn, tenant, dataset_id, version)
    with job_context(job_id, tenant):  # the request's line that links it to its job
        logger.info("build queued", extra={"fields": {"dataset": dataset, "version": version}})
    return BuildStarted(job_id=str(job_id))


def get_job(pool: ConnectionPool, tenant: str, job_id: str) -> JobOut:
    """GET /jobs/{job_id}. The same 404 for an id that is malformed, unknown, or another tenant's."""
    missing = not_found(f"There is no job {job_id!r}. Use the job_id that POST .../builds returned.")
    try:
        parsed = uuid.UUID(job_id)
    except ValueError:
        raise missing from None
    if str(parsed) != job_id.lower():  # uuid.UUID also reads braces, URNs and missing hyphens
        raise missing
    with pool.connection() as conn:
        job = jobs.get(conn, tenant, parsed)
    if job is None:
        raise missing
    return JobOut(
        job_id=str(job.job_id),
        dataset=job.dataset,
        version=job.version,
        status=job.status,
        rows_received=job.rows_received,
        rows_loaded=job.rows_loaded,
        rows_rejected=job.rows_rejected,
        error=job.error,
    )


# -- the worker side --------------------------------------------------------------------------------------------


@contextmanager
def _step(timings: dict[str, float], name: str) -> Iterator[None]:
    started = time.perf_counter()
    try:
        yield
    finally:
        timings[name] = round(time.perf_counter() - started, 4)


def _set_local(conn: psycopg.Connection, name: str, value: str) -> None:
    """SET LOCAL through set_config, so the value is a parameter (SET can't take one)."""
    conn.execute("SELECT set_config(%s, %s, true)", (name, value))


def _swap(
    conn: psycopg.Connection,
    claim: Claim,
    staging: builds.Tables,
    built: builds.Built,
    columns: Sequence[Column],
    settings: Settings,
    timings: dict[str, float],
) -> None:
    """Swap the staging tables in, retrying while the dataset or the live tables are busy.

    If this version is the active one, clean.d{id}_current reads its live table, so the old table can't be dropped
    while the view stands (and DROP ... CASCADE would silently remove the view). The view is dropped and created again
    over the new table in the same transaction: SQL consumers see the old build, then the new one, never neither."""
    for attempt in range(1, settings.swap_retries + 1):
        try:
            with conn.transaction():
                _set_local(conn, "lock_timeout", f"{settings.swap_lock_timeout_ms}ms")
                datasets.lock(conn, claim.dataset_id)
                if not jobs.hold(conn, claim):
                    raise ClaimLost
                live = builds.live_build(conn, claim.tenant_id, claim.dataset_id, claim.version)
                if live is not None and live[0] > claim.seq:
                    raise Superseded(
                        f"Superseded: job {live[1]} of this version finished first and is live, so readers already "
                        "see current data; this build's tables were discarded."
                    )
                rebuilding_active = activation.active_version(conn, claim.tenant_id, claim.dataset_id) == claim.version
                if rebuilding_active:
                    activation.drop_view(conn, claim.dataset_id)
                builds.swap(conn, staging, built)
                if rebuilding_active:
                    activation.create_view(conn, claim.dataset_id, claim.version, columns)
                timings["swap_tries"] = attempt
                jobs.succeed(
                    conn, claim, received=built.received, loaded=built.loaded, rejected=built.rejected, timings=timings
                )
            return
        except errors.LockNotAvailable:
            backoff = min(0.1 * 2**attempt, 2.0) * random.uniform(0.5, 1.0)  # noqa: S311  (jitter, not security)
            logger.info("swap waiting for locks", extra={"fields": {"try": attempt, "backoff_s": round(backoff, 3)}})
            time.sleep(backoff)
    raise BuildFailed(
        f"The build finished but could not swap in its tables: the dataset stayed busy for {settings.swap_retries} "
        "tries. Start the build again."
    )


def run_build(
    conn: psycopg.Connection, claim: Claim, settings: Settings, stopping: threading.Event | None = None
) -> None:
    """Run one claimed job to its end: succeeded (swapped in), failed (with its error), abandoned (claim lost), or
    re-queued (the worker is stopping and cancelled it). `conn` is the worker's own connection, in autocommit mode.
    Every line it logs names the job and its tenant."""
    with job_context(claim.job_id, claim.tenant_id):
        _run_build(conn, claim, settings, stopping)


def _run_build(conn: psycopg.Connection, claim: Claim, settings: Settings, stopping: threading.Event | None) -> None:
    timings: dict[str, float] = {}
    staging = builds.staging_tables(claim.dataset_id, claim.version, claim.seq, claim.attempt)
    started = time.perf_counter()
    try:
        with conn.transaction():
            # A re-claimed job may have left staging tables from its previous attempt. They are not ours to keep.
            builds.drop(conn, builds.staging_tables(claim.dataset_id, claim.version, claim.seq, claim.attempt - 1))
            name_row = conn.execute(
                "SELECT name FROM datasets WHERE tenant_id = %s AND dataset_id = %s",
                (claim.tenant_id, claim.dataset_id),
            ).fetchone()
            saved = versions.get(conn, claim.tenant_id, claim.dataset_id, claim.version)
        if name_row is None or saved is None:  # the foreign keys make this impossible
            raise BuildFailed("The dataset or version this job builds no longer exists.")
        columns = saved.columns

        with conn.transaction():
            _set_local(conn, "work_mem", settings.build_work_mem)
            _set_local(conn, "statement_timeout", f"{settings.build_statement_timeout_ms}ms")
            with _step(timings, "read"):
                received, raw_max_id = builds.read_rows(conn, claim.tenant_id, name_row[0], columns)
            with _step(timings, "reject"):
                builds.find_rejections(conn, columns)
            with _step(timings, "load"):
                loaded = builds.load(conn, columns, staging)
            with _step(timings, "index"):
                builds.index(conn, staging)
            with _step(timings, "analyze"):
                builds.analyze(conn, staging)
            with _step(timings, "verify"):
                rejected = builds.rejected_rows(conn)
                if received != loaded + rejected:
                    raise BuildFailed(
                        f"The build's counts did not add up ({received} rows read, {loaded} loaded, {rejected} "
                        "rejected), so nothing was replaced. Report the job_id."
                    )
        built = builds.Built(
            claim.tenant_id,
            claim.dataset_id,
            claim.version,
            claim.job_id,
            received,
            loaded,
            rejected,
            received,
            raw_max_id,
        )
        with _step(timings, "swap"):
            _swap(conn, claim, staging, built, columns, settings, timings)
        timings["total"] = round(time.perf_counter() - started, 4)
        conn.execute(
            "UPDATE jobs SET timings = %s WHERE job_id = %s AND attempts = %s",
            (Jsonb(timings), claim.job_id, claim.attempt),
        )
        logger.info(
            "build succeeded",
            extra={"fields": {"received": received, "loaded": loaded, "rejected": rejected, "timings": timings}},
        )
    except ClaimLost:
        logger.warning("build abandoned: another worker re-claimed the job")
        _drop_quietly(conn, staging)
    except BuildFailed as failure:
        _finish_failed(conn, claim, staging, str(failure), timings)
    except errors.QueryCanceled:
        if stopping is not None and stopping.is_set():
            _drop_quietly(conn, staging)
            jobs.requeue(conn, claim)
            logger.info("build interrupted by shutdown; job re-queued")
            return
        _finish_failed(
            conn,
            claim,
            staging,
            f"The build took longer than BUILD_STATEMENT_TIMEOUT_MS ({settings.build_statement_timeout_ms} ms) "
            "allows for one step. Raise it, or build again when the database is less busy.",
            timings,
        )
    except Exception:
        logger.exception("build failed")
        _finish_failed(conn, claim, staging, UNEXPECTED, timings)


def _drop_quietly(conn: psycopg.Connection, staging: builds.Tables) -> None:
    try:
        builds.drop(conn, staging)
    except psycopg.Error:
        logger.exception("could not drop staging tables %s; the worker's sweep will", staging.rows)


def _finish_failed(
    conn: psycopg.Connection, claim: Claim, staging: builds.Tables, error: str, timings: dict[str, float]
) -> None:
    logger.warning("build failed: %s", error, extra={"fields": {"timings": timings}})
    _drop_quietly(conn, staging)
    try:
        if not jobs.fail(conn, claim, error, timings):
            logger.warning("the failed build's job was re-claimed by another worker; left it alone")
    except psycopg.Error:
        logger.exception("could not record the build's failure; the job will be re-claimed when it goes stale")
