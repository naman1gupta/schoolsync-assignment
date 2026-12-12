"""The worker's threads (app/worker.py): re-claiming stale jobs, giving up after JOB_MAX_ATTEMPTS, sweeping orphaned
staging tables, keeping a long build alive, stopping gracefully, and logging with the job_id."""

from __future__ import annotations

import io
import itertools
import json
import logging
import time
from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest
from psycopg import sql

from app.db import builds as build_sql
from app.db import jobs
from app.logging import JsonFormatter
from app.worker import Worker
from tests.db.building import SR, Service, column

ROLL = column("Roll", "student_id", pid=True)


def wait_for(condition: Callable[[], bool], what: str, timeout_s: float = 30) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.02)


def job_row(service: Service, job_id: str) -> tuple[Any, ...]:
    row = service.conn.execute("SELECT status, attempts, error FROM jobs WHERE job_id = %s", (job_id,)).fetchone()
    assert row is not None
    return tuple(row)


@pytest.fixture
def fast(service: Service) -> Service:
    service.settings = service.settings.model_copy(
        update={"job_poll_s": 0.02, "job_heartbeat_s": 0.1, "job_stale_after_s": 1.0}
    )
    return service


@pytest.fixture
def started() -> Iterator[Callable[..., Worker]]:
    workers: list[Worker] = []

    def start(service: Service, threads: int = 1, **kwargs: Any) -> Worker:
        worker = Worker(service.settings, threads=threads, **kwargs)
        worker.start()
        workers.append(worker)
        return worker

    yield start
    for worker in workers:
        worker.stop(grace_s=2)


def test_a_stale_job_is_reclaimed_and_finishes(fast: Service, started: Callable[..., Worker]) -> None:
    fast.add_rows("students", [{"Roll": "1"}])
    version = fast.save_version("students", [ROLL])
    job_id = fast.queue("students", version)
    lost = fast.claim()  # a worker claims it, then dies without a word
    assert lost is not None
    fast.conn.execute("UPDATE jobs SET heartbeat_at = now() - interval '1 hour' WHERE job_id = %s", (job_id,))

    started(fast)
    wait_for(lambda: job_row(fast, job_id)[0] == "succeeded", "the re-claimed job to finish")

    assert job_row(fast, job_id) == ("succeeded", 2, None)
    assert not jobs.fail(fast.conn, lost, "too late", {})  # the first claim can no longer touch it
    assert fast.job(job_id)["rows_loaded"] == 1


def test_a_job_interrupted_too_often_is_given_up_and_its_tables_dropped(
    fast: Service, started: Callable[..., Worker]
) -> None:
    fast.add_rows("students", [{"Roll": "1"}])
    version = fast.save_version("students", [ROLL])
    job_id = fast.queue("students", version)
    claim = fast.claim()
    assert claim is not None
    fast.conn.execute(
        "UPDATE jobs SET attempts = 3, heartbeat_at = now() - interval '1 hour' WHERE job_id = %s", (job_id,)
    )
    leftover = build_sql.staging_tables(claim.dataset_id, claim.version, claim.seq, 3)
    fast.conn.execute(sql.SQL("CREATE TABLE {} (raw_id bigint)").format(leftover.identifiers()[0]))

    started(fast)
    wait_for(lambda: job_row(fast, job_id)[0] == "failed", "the job to be given up")

    _status, attempts, error = job_row(fast, job_id)
    assert attempts == 3
    assert error == jobs.EXHAUSTED.replace("{attempts}", "3")
    wait_for(lambda: not build_sql.staging_tables_in(fast.conn), "the orphaned staging table to be dropped", 5)


def test_the_sweep_drops_orphans_and_keeps_running_attempts(service: Service) -> None:
    service.add_rows("students", [{"Roll": "1"}])
    version = service.save_version("students", [ROLL])
    service.queue("students", version)
    claim = service.claim()
    assert claim is not None
    mine = build_sql.staging_tables(claim.dataset_id, version, claim.seq, claim.attempt)
    orphans = [
        build_sql.staging_tables(claim.dataset_id, version, claim.seq, claim.attempt - 1 or 99),
        build_sql.staging_tables(claim.dataset_id, version, claim.seq + 50, 1),
    ]
    for tables in [mine, *orphans]:
        for table in tables.identifiers():
            service.conn.execute(sql.SQL("CREATE TABLE {} (raw_id bigint)").format(table))
    service.conn.execute("CREATE TABLE clean.d1_v1_notes (x int)")  # not a staging name: never touched

    dropped = Worker.sweep(service.conn)

    assert sorted(dropped) == sorted(name for tables in orphans for name in (tables.rows, tables.rejected))
    left = {name for name, _seq, _attempt in build_sql.staging_tables_in(service.conn)}
    assert left == {mine.rows, mine.rejected}
    assert service.conn.execute("SELECT to_regclass('clean.d1_v1_notes') IS NOT NULL").fetchone() == (True,)


def slow_read(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    """Make every build's read step take `seconds` longer, inside the database (so a cancel interrupts it)."""
    read_rows = build_sql.read_rows

    def slow(conn: psycopg.Connection, *args: Any) -> Any:
        conn.execute("SELECT pg_sleep(%s)", (seconds,))
        return read_rows(conn, *args)

    monkeypatch.setattr(build_sql, "read_rows", slow)


def test_the_heartbeat_keeps_a_long_build_alive(
    fast: Service, started: Callable[..., Worker], monkeypatch: pytest.MonkeyPatch
) -> None:
    fast.add_rows("students", [{"Roll": "1"}])
    version = fast.save_version("students", [ROLL])
    job_id = fast.queue("students", version)
    slow_read(monkeypatch, 2.5)  # longer than JOB_STALE_AFTER_S (1 s): without heartbeats it would be re-claimed

    started(fast, threads=2)
    wait_for(lambda: job_row(fast, job_id)[0] == "succeeded", "the long build to finish")

    assert job_row(fast, job_id) == ("succeeded", 1, None)


def test_builds_of_one_version_run_one_after_another_and_the_last_asked_wins(
    fast: Service, started: Callable[..., Worker], monkeypatch: pytest.MonkeyPatch
) -> None:
    fast.add_rows("students", [{"Roll": "1"}])
    version = fast.save_version("students", [ROLL])
    slow_read(monkeypatch, 0.3)
    asked = [fast.queue("students", version) for _ in range(3)]

    started(fast, threads=3)
    wait_for(lambda: all(job_row(fast, j)[0] == "succeeded" for j in asked), "all three builds")

    spans = fast.conn.execute(
        "SELECT started_at, finished_at FROM jobs WHERE job_id = ANY(%s::uuid[]) ORDER BY seq", (asked,)
    ).fetchall()
    assert all(earlier[1] <= later[0] for earlier, later in itertools.pairwise(spans))
    assert fast.conn.execute("SELECT job_id::text FROM clean_tables").fetchone() == (asked[-1],)


def test_stopping_requeues_a_build_that_does_not_finish_in_time(fast: Service, monkeypatch: pytest.MonkeyPatch) -> None:
    fast.add_rows("students", [{"Roll": "1"}])
    version = fast.save_version("students", [ROLL])
    job_id = fast.queue("students", version)
    slow_read(monkeypatch, 30)
    worker = Worker(fast.settings, threads=1)
    worker.start()
    wait_for(lambda: job_row(fast, job_id)[0] == "running", "the build to start")

    started_at = time.monotonic()
    worker.stop(grace_s=0.3)

    assert time.monotonic() - started_at < 5
    assert job_row(fast, job_id) == ("queued", 1, None)
    assert build_sql.staging_tables_in(fast.conn) == []


def test_graceful_stops_never_use_up_attempts(fast: Service, monkeypatch: pytest.MonkeyPatch) -> None:
    """A38: three stops in a row, as many as JOB_MAX_ATTEMPTS allows crashes, and the job still succeeds, even after
    a crash on top. A queued job is always claimed again, so without that crash this test couldn't tell whether the
    stops had used up attempts: had they, the crashed claim would be the fourth and the job would be given up."""
    fast.add_rows("students", [{"Roll": "1"}])
    version = fast.save_version("students", [ROLL])
    job_id = fast.queue("students", version)
    with monkeypatch.context() as slow:
        slow_read(slow, 30)
        for stop in range(1, 4):
            worker = Worker(fast.settings, threads=1)
            worker.start()
            wait_for(lambda: job_row(fast, job_id)[0] == "running", "the build to start")
            worker.stop(grace_s=0.2)
            assert job_row(fast, job_id) == ("queued", stop, None)

    assert fast.claim() is not None  # then a worker claims it and dies without a word
    fast.conn.execute("UPDATE jobs SET heartbeat_at = now() - interval '1 hour' WHERE job_id = %s", (job_id,))

    worker = Worker(fast.settings, threads=1)
    worker.start()
    try:
        wait_for(lambda: job_row(fast, job_id)[0] == "succeeded", "the build to finish after three stops and a crash")
    finally:
        worker.stop(grace_s=2)
    assert fast.conn.execute("SELECT attempts, stops FROM jobs WHERE job_id = %s", (job_id,)).fetchone() == (5, 3)


def test_only_crashes_count_towards_the_limit(fast: Service) -> None:
    """After two stops and two crashes, a stale job has crashed twice: it is re-claimed, not given up."""
    fast.add_rows("students", [{"Roll": "1"}])
    version = fast.save_version("students", [ROLL])
    job_id = fast.queue("students", version)
    assert fast.claim() is not None
    fast.conn.execute(
        "UPDATE jobs SET attempts = 4, stops = 2, heartbeat_at = now() - interval '1 hour' WHERE job_id = %s",
        (job_id,),
    )

    def give_up() -> list[str]:
        exhausted = jobs.give_up_exhausted(fast.conn, stale_after_s=fast.settings.job_stale_after_s, max_attempts=3)
        return [str(claim.job_id) for claim in exhausted]

    assert give_up() == []
    reclaimed = fast.claim()
    assert reclaimed is not None
    assert (str(reclaimed.job_id), reclaimed.attempt) == (job_id, 5)

    fast.conn.execute("UPDATE jobs SET heartbeat_at = now() - interval '1 hour' WHERE job_id = %s", (job_id,))
    assert give_up() == [job_id]
    assert job_row(fast, job_id)[2] == jobs.EXHAUSTED.replace("{attempts}", "3")


@pytest.fixture
def json_logs() -> Iterator[Callable[[], list[dict[str, Any]]]]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    previous = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    try:
        yield lambda: [json.loads(line) for line in stream.getvalue().splitlines()]
    finally:
        root.removeHandler(handler)
        root.setLevel(previous)


def test_a_failed_build_logs_its_traceback_with_the_job_id_and_shows_one_sentence(
    fast: Service,
    started: Callable[..., Worker],
    monkeypatch: pytest.MonkeyPatch,
    json_logs: Callable[[], list[dict[str, Any]]],
) -> None:
    fast.add_rows("students", [{"Roll": "1"}])
    version = fast.save_version("students", [ROLL])
    job_id = fast.queue("students", version)

    def broken(*_args: object) -> None:
        raise RuntimeError("internal detail")

    monkeypatch.setattr(build_sql, "analyze", broken)
    started(fast)
    wait_for(lambda: job_row(fast, job_id)[0] == "failed", "the build to fail")

    error = fast.job(job_id)["error"]
    assert "internal detail" not in error
    assert "Traceback" not in error
    failure = [line for line in json_logs() if line["message"] == "build failed"]
    assert len(failure) == 1
    assert failure[0]["job_id"] == job_id
    assert "RuntimeError: internal detail" in failure[0]["exception"]
    assert all(line.get("job_id") == job_id for line in json_logs() if line["message"].startswith("build "))


def test_every_line_of_a_job_names_the_job_and_its_tenant(
    fast: Service, started: Callable[..., Worker], json_logs: Callable[[], list[dict[str, Any]]]
) -> None:
    """The worker's thread has no request to take a tenant from: the job gives it one, for every line it writes."""
    fast.add_rows("students", [{"Roll": "1"}], tenant=SR)
    version = fast.save_version("students", [ROLL], tenant=SR)
    job_id = fast.queue("students", version, tenant=SR)
    started(fast)
    wait_for(lambda: job_row(fast, job_id)[0] == "succeeded", "the build to succeed")

    lines = json_logs()
    of_the_job = [line for line in lines if line["job_id"] == job_id]
    assert {line["message"] for line in of_the_job} >= {"build queued", "build claimed"}
    assert {line["tenant"] for line in of_the_job} == {SR}
    assert [line for line in lines if line["logger"] == "schoolsync.builds" and line["job_id"] is None] == []
