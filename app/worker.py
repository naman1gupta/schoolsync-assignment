"""The build worker: BUILD_WORKERS threads that claim jobs from the jobs table and run them (ADR 0001 decision 5, A38).

- Each build thread holds its own connection. When idle it polls every JOB_POLL_S (about 200 ms): it first fails any
  stale job that has used all its attempts (and drops that job's staging tables), then claims a job (app/db/jobs.py:
  a stale running job first, so a crashed worker's job is picked up by any other, then the oldest queued one).
- One heartbeat thread, on a connection of its own, marks every job this process is running as alive every
  JOB_HEARTBEAT_S. A build's long statements never delay it. A job whose heartbeat is older than JOB_STALE_AFTER_S is
  re-claimed by any worker, here or in another process; after JOB_MAX_ATTEMPTS claims it is failed with a plain error.
- Orphaned staging tables (a build attempt that died before its swap) are dropped by a sweep when the worker starts,
  and after each job that did not succeed.
- stop() is graceful: no new claims; a build in progress gets `grace_s` to finish; after that its statement is
  cancelled and its job goes back to the queue for the next worker to run from the start. That uses up no attempt
  (A38): `stops` takes the claim back off the crash count, while `attempts` still fences out this worker.

Logs of a job carry its job_id and tenant (app.logging.job_context); a traceback goes only to the log.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Final

import psycopg
from psycopg import errors

from app.config import Settings
from app.db import builds, jobs
from app.db.jobs import Claim
from app.logging import job_context
from app.services.builds import run_build

logger = logging.getLogger("schoolsync.worker")

STOP_GRACE_S: Final = 10.0
"""How long stop() lets a running build finish before cancelling it."""


class Worker:
    def __init__(
        self,
        settings: Settings,
        conninfo: str | None = None,
        *,
        threads: int | None = None,
        run: Callable[[psycopg.Connection, Claim, Settings, threading.Event], None] = run_build,
    ) -> None:
        self.settings = settings
        self.conninfo = conninfo or settings.database_url
        self.threads = threads if threads is not None else settings.build_workers
        self._run = run
        self._stopping = threading.Event()  # no new claims; set first by stop()
        self._heartbeat_done = threading.Event()  # set last, once no build is running
        self._lock = threading.Lock()
        self._running: dict[int, tuple[Claim, psycopg.Connection]] = {}  # thread ident -> what it runs, and on what
        self._threads: list[threading.Thread] = []

    # -- lifecycle -------------------------------------------------------------------------------------------

    def start(self) -> None:
        self._sweep_once()
        self._threads = [threading.Thread(target=self._heartbeat_loop, name="build-heartbeat", daemon=True)]
        self._threads += [
            threading.Thread(target=self._build_loop, name=f"build-worker-{n}", daemon=True)
            for n in range(1, self.threads + 1)
        ]
        for thread in self._threads:
            thread.start()
        logger.info("worker started", extra={"fields": {"threads": self.threads}})

    def stop(self, grace_s: float = STOP_GRACE_S) -> None:
        """Stop claiming; give running builds `grace_s` in all to finish; cancel the rest (their jobs are re-queued);
        then stop the heartbeat, which kept the running builds alive until now."""
        self._stopping.set()
        builders = [thread for thread in self._threads if thread.name != "build-heartbeat"]
        deadline = time.monotonic() + grace_s
        for thread in builders:
            thread.join(max(0.0, deadline - time.monotonic()))
        with self._lock:
            busy = list(self._running.values())
        for _claim, conn in busy:
            conn.cancel_safe()
        for thread in builders:
            thread.join(grace_s)
        self._heartbeat_done.set()
        for thread in self._threads:
            thread.join(grace_s)
        logger.info("worker stopped", extra={"fields": {"cancelled": len(busy)}})

    def running(self) -> list[Claim]:
        with self._lock:
            return [claim for claim, _conn in self._running.values()]

    # -- the loops -------------------------------------------------------------------------------------------

    def _connect(self, name: str) -> psycopg.Connection:
        conn = psycopg.connect(self.conninfo, autocommit=True, application_name=f"schoolsync-{name}")
        conn.execute("SELECT set_config('statement_timeout', %s, false)", (f"{self.settings.statement_timeout_ms}ms",))
        return conn

    def _build_loop(self) -> None:
        conn: psycopg.Connection | None = None
        while not self._stopping.is_set():
            try:
                if conn is None or conn.closed:
                    conn = self._connect("worker")
                if not self._run_one(conn):
                    self._stopping.wait(self.settings.job_poll_s)
            except psycopg.OperationalError:
                logger.exception("worker lost its database connection; reconnecting")
                conn = None
                self._stopping.wait(1.0)
            except Exception:
                logger.exception("worker loop error")
                self._stopping.wait(1.0)
        if conn is not None:
            conn.close()

    def _run_one(self, conn: psycopg.Connection) -> bool:
        """Claim and run one job. False when there was nothing to do."""
        settings = self.settings
        exhausted = jobs.give_up_exhausted(
            conn, stale_after_s=settings.job_stale_after_s, max_attempts=settings.job_max_attempts
        )
        for gone in exhausted:
            with job_context(gone.job_id, gone.tenant_id):
                logger.warning("build given up after %s attempts", gone.attempt)
        if exhausted:
            self.sweep(conn)
        claim = jobs.claim(conn, stale_after_s=settings.job_stale_after_s, max_attempts=settings.job_max_attempts)
        if claim is None:
            return False
        ident = threading.get_ident()
        with self._lock:
            self._running[ident] = (claim, conn)
        try:
            with job_context(claim.job_id, claim.tenant_id):
                logger.info("build claimed", extra={"fields": {"attempt": claim.attempt, "version": claim.version}})
                self._run(conn, claim, settings, self._stopping)
        finally:
            with self._lock:
                self._running.pop(ident, None)
        self.sweep(conn)
        return True

    def _heartbeat_loop(self) -> None:
        conn: psycopg.Connection | None = None
        while not self._heartbeat_done.wait(self.settings.job_heartbeat_s):
            claims = self.running()
            if not claims:
                continue
            try:
                if conn is None or conn.closed:
                    conn = self._connect("heartbeat")
                jobs.heartbeat(conn, claims)
            except psycopg.Error:
                logger.exception("heartbeat failed; retrying")
                conn = None
        if conn is not None:
            conn.close()

    # -- orphaned staging tables -----------------------------------------------------------------------------

    def _sweep_once(self) -> None:
        try:
            with self._connect("sweep") as conn:
                self.sweep(conn)
        except psycopg.Error:
            logger.exception("could not sweep orphaned staging tables")

    @staticmethod
    def sweep(conn: psycopg.Connection) -> list[str]:
        """Drop every staging table whose build attempt is no longer running. The tables are listed BEFORE the
        running claims are read: a table that exists now was created by a claim made before, so if that claim is
        still running, the second read sees it. Waits at most a second for a table's lock, and skips it if busy."""
        found = builds.staging_tables_in(conn)
        if not found:
            return []
        alive = jobs.running_staging(conn)
        dropped = []
        for name, seq, attempt in found:
            if (seq, attempt) in alive:
                continue
            try:
                with conn.transaction():
                    conn.execute("SELECT set_config('lock_timeout', '1s', true)")
                    builds.drop_table(conn, name)
                dropped.append(name)
            except errors.LockNotAvailable:
                continue
        if dropped:
            logger.info("dropped orphaned staging tables", extra={"fields": {"tables": dropped}})
        return dropped
