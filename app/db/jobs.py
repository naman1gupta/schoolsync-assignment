"""Build jobs (the jobs table): created by the API, claimed and run by the worker (ADR 0001 decision 5, A38).

A job moves queued -> running -> succeeded or failed. Each claim adds one to `attempts`, and that number is the claim's
fencing token: every later write by the worker that holds the claim (heartbeat, failure, the swap's success) names it,
so a worker that lost its claim (it went quiet and another worker re-claimed the job) can no longer change the job.

Claims, in the order a worker tries them:
1. A running job whose heartbeat is older than `stale_after_s`, and that has attempts left: its worker is gone.
2. The queued job with the lowest seq whose (dataset, version) has no running build. jobs_one_running_build_idx
   (migration 0005) enforces "one running build per version" even when two workers race; the loser's UPDATE fails
   with a unique violation, rolls back, and the job stays queued for a later poll.

Both use SELECT ... FOR UPDATE SKIP LOCKED inside the UPDATE, so two workers never claim the same job.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

import psycopg
from psycopg import errors
from psycopg.types.json import Jsonb


@dataclass(frozen=True)
class Job:
    """A job as GET /jobs/{job_id} shows it."""

    job_id: uuid.UUID
    dataset: str
    version: int
    status: str
    rows_received: int | None
    rows_loaded: int | None
    rows_rejected: int | None
    error: str | None


@dataclass(frozen=True)
class Claim:
    """A job a worker holds. `attempt` is the fencing token (see the module docstring)."""

    job_id: uuid.UUID
    seq: int
    tenant_id: str
    dataset_id: int
    version: int
    attempt: int


EXHAUSTED: Final = (
    "The build's worker died {attempts} times before the build finished, so it was given up. Start it again with "
    "POST .../builds; if this keeps happening, report the job_id."
)

_RECLAIM = """
    UPDATE jobs
       SET attempts = attempts + 1, started_at = now(), heartbeat_at = now()
     WHERE job_id = (
           SELECT job_id FROM jobs
            WHERE status = 'running'
              AND heartbeat_at < now() - make_interval(secs => %(stale_after_s)s)
              AND attempts - stops < %(max_attempts)s  -- claims that ended in a crash (graceful stops don't count)
            ORDER BY seq
            LIMIT 1
              FOR UPDATE SKIP LOCKED)
    RETURNING job_id, seq, tenant_id, dataset_id, version, attempts
"""

_CLAIM = """
    UPDATE jobs
       SET status = 'running', attempts = attempts + 1, started_at = now(), heartbeat_at = now()
     WHERE job_id = (
           SELECT j.job_id FROM jobs j
            WHERE j.status = 'queued'
              AND NOT EXISTS (SELECT 1 FROM jobs r
                               WHERE r.dataset_id = j.dataset_id AND r.version = j.version AND r.status = 'running')
            ORDER BY j.seq
            LIMIT 1
              FOR UPDATE SKIP LOCKED)
    RETURNING job_id, seq, tenant_id, dataset_id, version, attempts
"""


def create(conn: psycopg.Connection, tenant_id: str, dataset_id: int, version: int) -> uuid.UUID:
    row = conn.execute(
        "INSERT INTO jobs (tenant_id, dataset_id, version) VALUES (%s, %s, %s) RETURNING job_id",
        (tenant_id, dataset_id, version),
    ).fetchone()
    if row is None:
        raise RuntimeError("INSERT ... RETURNING returned no row")
    job_id: uuid.UUID = row[0]
    return job_id


def get(conn: psycopg.Connection, tenant_id: str, job_id: uuid.UUID) -> Job | None:
    row = conn.execute(
        """
        SELECT j.job_id, d.name, j.version, j.status, j.rows_received, j.rows_loaded, j.rows_rejected, j.error
          FROM jobs j
          JOIN datasets d ON d.dataset_id = j.dataset_id AND d.tenant_id = j.tenant_id
         WHERE j.tenant_id = %s AND j.job_id = %s
        """,
        (tenant_id, job_id),
    ).fetchone()
    return None if row is None else Job(*row)


def pending(conn: psycopg.Connection, tenant_id: str, dataset_id: int, version: int) -> uuid.UUID | None:
    """The newest queued or running build of this version, if any: activation waits for it rather than queue another
    (a retried activation finds the build its first attempt started)."""
    row = conn.execute(
        """
        SELECT job_id FROM jobs
         WHERE tenant_id = %s AND dataset_id = %s AND version = %s AND status IN ('queued', 'running')
         ORDER BY seq DESC
         LIMIT 1
        """,
        (tenant_id, dataset_id, version),
    ).fetchone()
    return None if row is None else row[0]


def _claim(row: tuple[Any, ...] | None) -> Claim | None:
    if row is None:
        return None
    job_id, seq, tenant_id, dataset_id, version, attempts = row
    return Claim(job_id, int(seq), str(tenant_id), int(dataset_id), int(version), int(attempts))


def claim(conn: psycopg.Connection, *, stale_after_s: float, max_attempts: int) -> Claim | None:
    """The next job for this worker, or None. Call it in autocommit mode: each claim commits at once."""
    params = {"stale_after_s": stale_after_s, "max_attempts": max_attempts}
    reclaimed = _claim(conn.execute(_RECLAIM, params).fetchone())
    if reclaimed is not None:
        return reclaimed
    try:
        with conn.transaction():
            return _claim(conn.execute(_CLAIM, params).fetchone())
    except errors.UniqueViolation:  # another worker started this version's build at the same instant
        return None


def give_up_exhausted(conn: psycopg.Connection, *, stale_after_s: float, max_attempts: int) -> list[Claim]:
    """Fail every stale running job that has used all its attempts. Returns them, so their staging can be dropped."""
    rows = conn.execute(
        """
        UPDATE jobs
           SET status = 'failed', finished_at = now(),
               error = replace(%(error)s, '{attempts}', (attempts - stops)::text)
         WHERE status = 'running'
           AND heartbeat_at < now() - make_interval(secs => %(stale_after_s)s)
           AND attempts - stops >= %(max_attempts)s
        RETURNING job_id, seq, tenant_id, dataset_id, version, attempts
        """,
        {"error": EXHAUSTED, "stale_after_s": stale_after_s, "max_attempts": max_attempts},
    ).fetchall()
    return [claim for claim in map(_claim, rows) if claim is not None]


def heartbeat(conn: psycopg.Connection, claims: Iterable[Claim]) -> int:
    """Mark these claims alive; a claim that was lost (re-claimed by another worker) is left alone."""
    held = list(claims)
    if not held:
        return 0
    cursor = conn.execute(
        """
        UPDATE jobs SET heartbeat_at = now()
         WHERE status = 'running'
           AND (job_id, attempts) IN (SELECT * FROM unnest(%s::uuid[], %s::integer[]))
        """,
        ([c.job_id for c in held], [c.attempt for c in held]),
    )
    return cursor.rowcount


def hold(conn: psycopg.Connection, claim: Claim) -> bool:
    """Inside a transaction: lock the job's row if this claim still holds it. False means the claim was lost."""
    row = conn.execute(
        "SELECT 1 FROM jobs WHERE job_id = %s AND attempts = %s AND status = 'running' FOR UPDATE",
        (claim.job_id, claim.attempt),
    ).fetchone()
    return row is not None


def succeed(
    conn: psycopg.Connection, claim: Claim, *, received: int, loaded: int, rejected: int, timings: Mapping[str, float]
) -> None:
    """Inside the swap's transaction, after hold(): the job is done and its counts are final."""
    conn.execute(
        """
        UPDATE jobs
           SET status = 'succeeded', finished_at = now(), error = NULL,
               rows_received = %s, rows_loaded = %s, rows_rejected = %s, timings = %s
         WHERE job_id = %s AND attempts = %s
        """,
        (received, loaded, rejected, Jsonb(dict(timings)), claim.job_id, claim.attempt),
    )


def fail(conn: psycopg.Connection, claim: Claim, error: str, timings: Mapping[str, float]) -> bool:
    """The job failed with this one-sentence error. False if the claim was lost (then the job is someone else's)."""
    cursor = conn.execute(
        """
        UPDATE jobs SET status = 'failed', finished_at = now(), error = %s, timings = %s
         WHERE job_id = %s AND attempts = %s AND status = 'running'
        """,
        (error, Jsonb(dict(timings)), claim.job_id, claim.attempt),
    )
    return cursor.rowcount == 1


def record_timings(conn: psycopg.Connection, claim: Claim, timings: Mapping[str, float]) -> None:
    """After the swap committed: the build's step timings, including the swap and the total. Fenced by the claim's
    attempt, so a worker that lost its claim writes nothing."""
    conn.execute(
        "UPDATE jobs SET timings = %s WHERE tenant_id = %s AND job_id = %s AND attempts = %s",
        (Jsonb(dict(timings)), claim.tenant_id, claim.job_id, claim.attempt),
    )


def requeue(conn: psycopg.Connection, claim: Claim) -> bool:
    """Put a job back in the queue (the worker is stopping). A graceful stop doesn't use up an attempt (A38): the
    claim still counts in `attempts`, the fencing token, and `stops` takes it back off the crash count."""
    cursor = conn.execute(
        """
        UPDATE jobs SET status = 'queued', started_at = NULL, heartbeat_at = NULL, stops = stops + 1
         WHERE job_id = %s AND attempts = %s AND status = 'running'
        """,
        (claim.job_id, claim.attempt),
    )
    return cursor.rowcount == 1


def running_staging(conn: psycopg.Connection) -> set[tuple[int, int]]:
    """(seq, attempt) of every claim that is still running: the staging tables that are not orphans."""
    rows = conn.execute("SELECT seq, attempts FROM jobs WHERE status = 'running'").fetchall()
    return {(int(seq), int(attempts)) for seq, attempts in rows}
