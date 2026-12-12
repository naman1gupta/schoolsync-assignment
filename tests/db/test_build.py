"""Builds, run on the test's own connection (tests/db/building.py): what is loaded, what is rejected and why, how
builds replace and coexist, and what a failed build leaves behind.

A version can be approved only when its data checks pass, so most tests save the version on clean rows and then add
the rows that a build must reject, as a later load would.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import psycopg
import pytest

from app.db import builds as build_sql
from app.db import jobs
from app.services import builds
from tests.db.building import Service, column

ROLL = column("Roll", "student_id", pid=True)
MARKS = column("Marks", "marks", "integer")
MAX = column("Max", "max_marks", "integer", empty=True)


def staging_left(service: Service, conn: psycopg.Connection | None = None) -> list[str]:
    return [name for name, _seq, _attempt in build_sql.staging_tables_in(conn or service.conn)]


def clean_tables(service: Service) -> list[tuple[Any, ...]]:
    return service.conn.execute(
        "SELECT version, rows_received, rows_loaded, rows_rejected, raw_count FROM clean_tables ORDER BY version"
    ).fetchall()


def test_every_row_is_counted_once_and_every_bad_value_is_listed(service: Service) -> None:
    service.add_rows("marks", [{"Roll": "1", "Marks": "10", "Max": "50"}, {"Roll": "2", "Marks": "7"}])
    version = service.save_version("marks", [ROLL, MARKS, MAX])
    service.add_rows(
        "marks",
        [
            ("late.csv", 1, {"Roll": "3", "Marks": "x", "Max": "y"}),  # two bad values: one row, listed twice
            ("late.csv", 2, {"Roll": "4", "Marks": " \t"}),  # whitespace only, and Marks can't be empty
            ("late.csv", 3, {"Marks": "5", "Max": None}),  # no ID; a JSON null Max is just empty
            ("late.csv", 4, {"Roll": "5", "Marks": "+8", "Max": ""}),
        ],
    )

    job = service.build("marks", version)

    assert job | {"job_id": None} == {
        "job_id": None,
        "dataset": "marks",
        "version": version,
        "status": "succeeded",
        "rows_received": 6,
        "rows_loaded": 3,
        "rows_rejected": 3,
        "error": None,
    }
    assert service.all_rejected("marks", version) == [
        {"source_file": "late.csv", "source_row": 1, "column": "Marks", "value": "x", "reason": "cannot_convert"},
        {"source_file": "late.csv", "source_row": 1, "column": "Max", "value": "y", "reason": "cannot_convert"},
        {"source_file": "late.csv", "source_row": 2, "column": "Marks", "value": " \t", "reason": "empty_not_allowed"},
        {"source_file": "late.csv", "source_row": 3, "column": "Roll", "value": None, "reason": "empty_not_allowed"},
    ]
    assert list(service.all_rows("marks", version)) == [
        {"source_file": "late.csv", "source_row": 4, "student_id": "5", "marks": 8, "max_marks": None},
        {"source_file": "test.csv", "source_row": 1, "student_id": "1", "marks": 10, "max_marks": 50},
        {"source_file": "test.csv", "source_row": 2, "student_id": "2", "marks": 7, "max_marks": None},
    ]
    assert clean_tables(service) == [(version, 6, 3, 3, 6)]
    assert staging_left(service) == []


def test_building_again_replaces_and_reads_the_raw_rows_as_they_are_now(service: Service) -> None:
    service.add_rows("marks", [{"Roll": "1", "Marks": "10"}, {"Roll": "2", "Marks": "20"}])
    version = service.save_version("marks", [ROLL, MARKS])
    first = service.build("marks", version)
    again = service.build("marks", version)
    service.add_rows("marks", [("more.csv", 1, {"Roll": "3", "Marks": "bad"})])
    third = service.build("marks", version)

    assert [(j["rows_received"], j["rows_loaded"], j["rows_rejected"]) for j in (first, again, third)] == [
        (2, 2, 0),
        (2, 2, 0),
        (3, 2, 1),
    ]
    assert len(list(service.all_rows("marks", version))) == 2
    assert len(service.all_rejected("marks", version)) == 1
    assert clean_tables(service) == [(version, 3, 2, 1, 3)]
    tables = service.conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'clean' ORDER BY tablename"
    ).fetchall()
    assert [t for (t,) in tables] == ["d1_v1", "d1_v1_rej"]


def test_versions_coexist(service: Service) -> None:
    service.add_rows("students", [{"Roll": "1", "Name": "Asha", "House": "Red"}])
    v1 = service.save_version("students", [ROLL, column("Name", "student_name")])
    service.build("students", v1)
    v2 = service.save_version("students", [ROLL, column("Name", "student_name"), column("House", "house")])
    service.build("students", v2)

    assert list(service.all_rows("students", v1)) == [
        {"source_file": "test.csv", "source_row": 1, "student_id": "1", "student_name": "Asha"}
    ]
    assert list(service.all_rows("students", v2)) == [
        {"source_file": "test.csv", "source_row": 1, "student_id": "1", "student_name": "Asha", "house": "Red"}
    ]


def test_the_default_version_is_the_highest_built_one(service: Service) -> None:
    service.add_rows("students", [{"Roll": "1", "Name": "Asha", "House": "Red"}])
    v1 = service.save_version("students", [ROLL, column("Name", "student_name")])
    service.build("students", v1)
    v2 = service.save_version("students", [ROLL, column("Name", "student_name"), column("House", "house")])

    assert service.rows_page("students")["version"] == v1  # v2 is saved but not built
    service.build("students", v2)
    assert service.rows_page("students")["version"] == v2
    service.build("students", v1)  # rebuilding an older version doesn't make it the default
    assert service.rows_page("students")["version"] == v2


@pytest.mark.parametrize(
    ("integer_id", "values", "rejected_rows"),
    [
        pytest.param(True, ["007", "7", "+7", "8"], [2, 3], id="integer: 007, 7 and +7 are one ID"),
        pytest.param(False, ["A", "A ", "\tA", "a"], [2, 3], id="text: trimmed values compare, case still counts"),
    ],
)
def test_duplicate_id_compares_typed_values(
    service: Service, integer_id: bool, values: list[str], rejected_rows: list[int]
) -> None:
    roll = column("Roll", "student_id", "integer" if integer_id else "text", pid=True)
    service.add_rows("ids", [{"Roll": "1000"}])
    version = service.save_version("ids", [roll])
    service.add_rows("ids", [("late.csv", n, {"Roll": value}) for n, value in enumerate(values, 1)])

    job = service.build("ids", version)

    assert (job["rows_received"], job["rows_loaded"], job["rows_rejected"]) == (5, 3, 2)
    assert service.all_rejected("ids", version) == [
        {"source_file": "late.csv", "source_row": n, "column": None, "value": None, "reason": "duplicate_id"}
        for n in rejected_rows
    ]


def test_duplicate_id_keeps_the_lowest_row_in_C_order_then_by_raw_id(service: Service) -> None:  # noqa: N802
    service.add_rows("ids", [("z.csv", 1, {"Roll": "1", "Name": "z"})])
    version = service.save_version("ids", [ROLL, column("Name", "student_name")])
    # "B.csv" comes before "b.csv" in C order (en_US would put b first); the repeated (file, row) pairs are told
    # apart by raw id, the lower one first.
    service.add_rows(
        "ids",
        [
            ("b.csv", 1, {"Roll": "7", "Name": "b"}),
            ("B.csv", 5, {"Roll": "7", "Name": "B, first"}),
            ("B.csv", 5, {"Roll": "7", "Name": "B, second"}),
            ("a.csv", 9, {"Roll": "7", "Name": "a, rejected first: a bad value", "Bad": "x"}),
        ],
    )

    service.build("ids", version)

    kept = [row for row in service.all_rows("ids", version) if row["student_id"] == "7"]
    assert kept == [{"source_file": "B.csv", "source_row": 5, "student_id": "7", "student_name": "B, first"}]
    rejected = service.all_rejected("ids", version)
    assert [(r["source_file"], r["source_row"], r["reason"]) for r in rejected] == [
        ("B.csv", 5, "duplicate_id"),
        ("a.csv", 9, "duplicate_id"),
        ("b.csv", 1, "duplicate_id"),
    ]


def test_a_row_with_a_bad_value_never_claims_an_id(service: Service) -> None:
    service.add_rows("marks", [{"Roll": "1", "Marks": "1"}])
    version = service.save_version("marks", [ROLL, MARKS])
    service.add_rows("marks", [("a.csv", 1, {"Roll": "7", "Marks": "x"}), ("b.csv", 1, {"Roll": "7", "Marks": "2"})])

    service.build("marks", version)

    assert [r["reason"] for r in service.all_rejected("marks", version)] == ["cannot_convert"]
    assert {"source_file": "b.csv", "source_row": 1, "student_id": "7", "marks": 2} in service.all_rows("marks")


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        pytest.param([{"Other": "x"}, {"Other": "y"}], (2, 0, 2), id="rows without any of its columns"),
        pytest.param([], (0, 0, 0), id="no raw rows at all"),
    ],
)
def test_a_version_whose_columns_appear_in_no_raw_row_still_builds(
    service: Service, rows: list[dict[str, str]], expected: tuple[int, int, int]
) -> None:
    service.add_rows("odd", [{"Roll": "1", "Note": "n"}])
    version = service.save_version("odd", [ROLL, column("Note", "remarks", empty=True)])
    service.conn.execute("DELETE FROM raw_records WHERE dataset = 'odd'")  # a re-load with other columns
    service.add_rows("odd", rows)

    job = service.build("odd", version)

    assert job["status"] == "succeeded"
    assert (job["rows_received"], job["rows_loaded"], job["rows_rejected"]) == expected
    assert service.all_rejected("odd", version) == [
        {"source_file": "test.csv", "source_row": n, "column": "Roll", "value": None, "reason": "empty_not_allowed"}
        for n in range(1, len(rows) + 1)
    ]
    assert service.rows_page("odd", version)["rows"] == []


def test_paging_across_a_repeated_source_row_neither_skips_nor_repeats(service: Service) -> None:
    service.add_rows("pages", [("a.csv", 1, {"Roll": "0"})])
    version = service.save_version("pages", [ROLL])
    service.add_rows(
        "pages",
        [
            ("a.csv", 2, {"Roll": "1"}),
            ("a.csv", 2, {"Roll": "2"}),
            ("a.csv", 2, {"Roll": "3"}),
            ("a.csv", 3, {"Roll": "4"}),
        ],
    )
    service.build("pages", version)

    for limit in (1, 2, 3):
        assert [row["student_id"] for row in service.all_rows("pages", version, limit=limit)] == [
            "0",
            "1",
            "2",
            "3",
            "4",
        ]


def test_readers_see_the_previous_build_until_the_swap_commits(service: Service) -> None:
    service.add_rows("marks", [{"Roll": "1", "Marks": "1"}])
    version = service.save_version("marks", [ROLL, MARKS])
    service.build("marks", version)
    service.add_rows("marks", [("more.csv", 1, {"Roll": "2", "Marks": "2"})])
    job_id = service.queue("marks", version)
    claim = service.claim()
    assert claim is not None

    with (
        psycopg.connect(service.url) as holder,  # the test holds the dataset lock the swap needs
        psycopg.connect(service.url, autocommit=True) as observer,
    ):
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (claim.dataset_id,))
        thread = threading.Thread(target=builds.run_build, args=(service.conn, claim, service.settings))
        thread.start()
        deadline = time.monotonic() + 30
        while not staging_left(service, observer) or not waiting_for_the_lock(observer):
            assert time.monotonic() < deadline, "the build never reached its swap"
            time.sleep(0.02)

        assert [row["student_id"] for row in service.all_rows("marks", version)] == ["1"]  # the previous build
        assert service.job(job_id)["status"] == "running"
        holder.rollback()  # release the lock

    thread.join(30)
    assert service.job(job_id)["status"] == "succeeded"
    assert [row["student_id"] for row in service.all_rows("marks", version)] == ["2", "1"]


def waiting_for_the_lock(conn: psycopg.Connection) -> bool:
    row = conn.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted").fetchone()
    return bool(row and row[0])


def test_a_swap_that_never_gets_its_locks_fails_and_changes_nothing(service: Service) -> None:
    service.add_rows("marks", [{"Roll": "1", "Marks": "1"}])
    version = service.save_version("marks", [ROLL, MARKS])
    service.build("marks", version)
    job_id = service.queue("marks", version)
    claim = service.claim()
    assert claim is not None
    impatient = service.settings.model_copy(update={"swap_lock_timeout_ms": 20, "swap_retries": 2})

    with psycopg.connect(service.url) as holder:
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (claim.dataset_id,))
        builds.run_build(service.conn, claim, impatient)

    job = service.job(job_id)
    assert job["status"] == "failed"
    assert job["error"] == (
        "The build finished but could not swap in its tables: the dataset stayed busy for 2 tries. "
        "Start the build again."
    )
    assert (job["rows_received"], job["rows_loaded"], job["rows_rejected"]) == (None, None, None)
    assert staging_left(service) == []
    assert clean_tables(service) == [(version, 1, 1, 0, 1)]


def test_one_build_of_a_version_runs_at_a_time_and_the_newer_one_wins(service: Service) -> None:
    service.add_rows("marks", [{"Roll": "1", "Marks": "1", "Max": "5"}])
    v1 = service.save_version("marks", [ROLL, MARKS])
    v2 = service.save_version("marks", [ROLL, MARKS, MAX])
    older, newer, other = service.queue("marks", v1), service.queue("marks", v1), service.queue("marks", v2)

    with psycopg.connect(service.url, autocommit=True) as second_worker:
        first = service.claim()
        assert first is not None
        assert str(first.job_id) == older
        took = service.claim(second_worker)  # the newer build of v1 must wait; v2's build may run meanwhile
        assert took is not None
        assert str(took.job_id) == other
        assert service.claim(second_worker) is None
        builds.run_build(service.conn, first, service.settings)
        builds.run_build(second_worker, took, service.settings)
    service.run_next()

    assert [service.job(j)["status"] for j in (older, newer, other)] == ["succeeded"] * 3
    live = service.conn.execute("SELECT job_id::text FROM clean_tables WHERE version = %s", (v1,)).fetchone()
    assert live == (newer,)


def test_an_older_build_never_replaces_a_newer_one(service: Service) -> None:
    """The swap's own guard: even if an older job reached its swap after a newer one (the claim order makes that
    impossible today), it is refused."""
    service.add_rows("marks", [{"Roll": "1", "Marks": "1"}])
    version = service.save_version("marks", [ROLL, MARKS])
    older, newer = service.queue("marks", version), service.queue("marks", version)
    service.run_next()
    service.run_next()
    # bring the older job back to life, as a worker that missed everything would see it
    row = service.conn.execute(
        "UPDATE jobs SET status = 'running', attempts = attempts + 1 WHERE job_id = %s"
        " RETURNING job_id, seq, tenant_id, dataset_id, version, attempts",
        (older,),
    ).fetchone()
    stale = jobs.Claim(row[0], row[1], row[2], row[3], row[4], row[5])  # type: ignore[index]

    builds.run_build(service.conn, stale, service.settings)

    assert service.job(older)["error"] == (
        f"Superseded: job {newer} of this version finished first and is live, so readers already see current data;"
        " this build's tables were discarded."
    )
    live = service.conn.execute("SELECT job_id::text FROM clean_tables WHERE version = %s", (version,)).fetchone()
    assert live == (newer,)
    assert staging_left(service) == []


def test_a_worker_that_lost_its_claim_changes_nothing(service: Service) -> None:
    service.add_rows("marks", [{"Roll": "1", "Marks": "1"}])
    version = service.save_version("marks", [ROLL, MARKS])
    job_id = service.queue("marks", version)
    claim = service.claim()
    assert claim is not None
    service.conn.execute("UPDATE jobs SET attempts = attempts + 1 WHERE job_id = %s", (job_id,))  # re-claimed

    builds.run_build(service.conn, claim, service.settings)

    assert service.job(job_id)["status"] == "running"  # still the other worker's
    assert clean_tables(service) == []
    assert staging_left(service) == []
    assert not jobs.fail(service.conn, claim, "late", {})


def test_a_build_that_runs_out_of_time_fails_with_a_plain_sentence(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PostgreSQL cancels a step that outlasts BUILD_STATEMENT_TIMEOUT_MS. One real step sleeps first, so the timeout
    fires on any machine: a fast one builds 2,000 rows in under 1 ms a statement, and then nothing would time out."""
    service.add_rows("marks", [{"Roll": str(n), "Marks": str(n)} for n in range(1, 2001)])
    version = service.save_version("marks", [ROLL, MARKS])
    job_id = service.queue("marks", version)
    claim = service.claim()
    assert claim is not None
    analyze = build_sql.analyze

    def slow_analyze(conn: psycopg.Connection, tables: build_sql.Tables) -> None:
        conn.execute("SELECT pg_sleep(0.5)")
        analyze(conn, tables)

    monkeypatch.setattr(build_sql, "analyze", slow_analyze)

    builds.run_build(service.conn, claim, service.settings.model_copy(update={"build_statement_timeout_ms": 1}))

    job = service.job(job_id)
    assert job["status"] == "failed"
    assert job["error"] == (
        "The build took longer than BUILD_STATEMENT_TIMEOUT_MS (1 ms) allows for one step. Raise it, or build again "
        "when the database is less busy."
    )
    assert staging_left(service) == []


def test_an_unexpected_failure_shows_no_details_and_keeps_nothing(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    service.add_rows("marks", [{"Roll": "1", "Marks": "1"}])
    version = service.save_version("marks", [ROLL, MARKS])
    job_id = service.queue("marks", version)

    def broken(*_args: object) -> None:
        raise RuntimeError("secret internals at line 42")

    monkeypatch.setattr(build_sql, "analyze", broken)
    service.run_next()

    job = service.job(job_id)
    assert job["status"] == "failed"
    assert job["error"] == builds.UNEXPECTED
    assert "secret" not in job["error"]
    assert "Traceback" not in job["error"]
    assert staging_left(service) == []
    assert clean_tables(service) == []


def test_counts_that_do_not_add_up_fail_loudly_and_swap_nothing(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    service.add_rows("marks", [{"Roll": "1", "Marks": "1"}, {"Roll": "2", "Marks": "2"}])
    version = service.save_version("marks", [ROLL, MARKS])
    service.build("marks", version)
    job_id = service.queue("marks", version)
    monkeypatch.setattr(build_sql, "rejected_rows", lambda _conn: 1)  # as if a row were both loaded and rejected

    service.run_next()

    assert service.job(job_id)["error"] == (
        "The build's counts did not add up (2 rows read, 2 loaded, 1 rejected), so nothing was replaced. "
        "Report the job_id."
    )
    assert clean_tables(service) == [(version, 2, 2, 0, 2)]
    assert staging_left(service) == []


def test_the_fingerprint_is_what_the_build_read(service: Service) -> None:
    ids = service.add_rows("marks", [{"Roll": "1", "Marks": "1"}, {"Roll": "2", "Marks": "2"}])
    service.add_rows("other", [{"Roll": "9"}])  # another dataset's rows don't count
    version = service.save_version("marks", [ROLL, MARKS])
    service.build("marks", version)

    row = service.conn.execute("SELECT raw_count, raw_max_id FROM clean_tables").fetchone()
    assert row == (2, max(ids))


def test_hostile_names_stay_values(service: Service) -> None:
    """Source column names and empty_values are parameters; meanings are an enum; table names are integers."""
    hostile = 'x"; DROP TABLE raw_records; --'
    service.add_rows("marks", [{hostile: "1", "Marks": "'); DROP TABLE jobs; --"}])
    version = service.save_version(
        "marks",
        [
            column(hostile, "student_id", pid=True),
            column("Marks", "marks", empty=True, empty_values=["'); DROP TABLE jobs; --"]),
        ],
    )
    job = service.build("marks", version)

    assert job["status"] == "succeeded"
    assert list(service.all_rows("marks", version)) == [
        {"source_file": "test.csv", "source_row": 1, "student_id": "1", "marks": None}
    ]
    assert service.conn.execute("SELECT count(*) FROM raw_records").fetchone() == (1,)


def test_a_job_shows_null_counts_and_error_until_it_succeeds(service: Service) -> None:
    service.add_rows("marks", [{"Roll": "1", "Marks": "1"}])
    version = service.save_version("marks", [ROLL, MARKS])
    job_id = service.queue("marks", version)
    nothing_yet = {"rows_received": None, "rows_loaded": None, "rows_rejected": None, "error": None}

    assert service.job(job_id) == {"job_id": job_id, "dataset": "marks", "version": version, "status": "queued"} | (
        nothing_yet
    )
    claim = service.claim()
    assert claim is not None
    assert service.job(job_id) | {"status": None} == {**service.job(job_id), **nothing_yet, "status": None}
    assert service.job(job_id)["status"] == "running"
    builds.run_build(service.conn, claim, service.settings)
    assert service.job(job_id)["rows_loaded"] == 1
