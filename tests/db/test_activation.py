"""Activate and roll back on a real database (ADR 0001 decision 7; A2, A18, A19): what is compared, how rows are
matched, when a build is (re)made, the 503 and the retry, the view for SQL consumers, and two activations at once."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from app.api.problem_codes import PROBLEM_CODES
from app.db import activation as repo
from app.db import builds as build_sql
from app.db.builds import live_tables
from app.domain.design import Meaning
from app.services import activation
from app.services.errors import ServiceError
from app.worker import Worker
from tests.db.building import GV, Service, column

ROLL = column("Roll", "student_id", pid=True)
ALT = column("Alt", "student_id", pid=True)
MAX = column("Max", "max_marks", "integer")
ROWS = 1000
DS = "marks"


def marks(typ: str, source: str = "Marks", meaning: str = "marks") -> dict[str, Any]:
    return column(source, meaning, typ)


def raw(changes: dict[int, dict[str, str]] | None = None, n: int = ROWS) -> list[dict[str, str]]:
    """Rows 1..n of test.csv: Roll 0001.., Alt = Roll, Marks = row % 50, Max = 50; `changes` edits some rows."""
    rows = []
    for i in range(1, n + 1):
        row = {"Roll": f"{i:04d}", "Alt": f"{i:04d}", "Marks": str(i % 50), "Max": "50"}
        row.update((changes or {}).get(i, {}))
        rows.append(row)
    return rows


SUM_OF_MARKS = sum(i % 50 for i in range(1, ROWS + 1))  # 24500


def activate(service: Service, version: int, dataset: str = DS, **settings: Any) -> int:
    chosen = service.settings.model_copy(update=settings) if settings else service.settings
    return activation.activate(service.pool, GV, dataset, version, chosen).active_version


def status_of(error: ServiceError) -> int | None:
    """The HTTP status the API answers this refusal with (app/api/problem_codes.py)."""
    return PROBLEM_CODES[error.code].status


def refused(service: Service, version: int, dataset: str = DS, **settings: Any) -> ServiceError:
    with pytest.raises(ServiceError) as caught:
        activate(service, version, dataset, **settings)
    return caught.value


def rollback(service: Service, version: int, dataset: str = DS) -> int:
    return activation.rollback(service.pool, GV, dataset, version, service.settings).active_version


def dataset_id(service: Service, dataset: str = DS) -> int:
    row = service.conn.execute("SELECT dataset_id FROM datasets WHERE tenant_id = %s AND name = %s", (GV, dataset))
    found = row.fetchone()
    assert found is not None
    return int(found[0])


def active(service: Service, dataset: str = DS) -> int | None:
    return repo.active_version(service.conn, GV, dataset_id(service, dataset))


def stack(service: Service, dataset: str = DS) -> list[int]:
    """The activation stack, bottom first."""
    rows = service.conn.execute(
        "SELECT version FROM activation_log WHERE dataset_id = %s AND rolled_back_at IS NULL ORDER BY id",
        (dataset_id(service, dataset),),
    ).fetchall()
    return [int(row[0]) for row in rows]


def jobs_of(service: Service, version: int, dataset: str = DS) -> list[tuple[str, str]]:
    rows = service.conn.execute(
        "SELECT job_id::text, status FROM jobs WHERE dataset_id = %s AND version = %s ORDER BY seq",
        (dataset_id(service, dataset), version),
    ).fetchall()
    return [(str(row[0]), str(row[1])) for row in rows]


def view(service: Service, dataset: str = DS) -> tuple[list[str], int]:
    """clean.d{id}_current: its column names and how many rows it shows."""
    name = repo.current_view(dataset_id(service, dataset))
    with service.conn.cursor() as cur:
        cur.execute(psycopg.sql.SQL("SELECT * FROM {} LIMIT 0").format(psycopg.sql.Identifier("clean", name)))
        names = [d.name for d in cur.description or ()]
        counted = cur.execute(
            psycopg.sql.SQL("SELECT count(*) FROM {}").format(psycopg.sql.Identifier("clean", name))
        ).fetchone()
    assert counted is not None
    return names, int(counted[0])


def built(service: Service, *designs: list[dict[str, Any]], dataset: str = DS) -> list[int]:
    """Save each design as a version and build it here; returns the versions."""
    saved = [service.save_version(dataset, design) for design in designs]
    for version in saved:
        assert service.build(dataset, version)["status"] == "succeeded"
    return saved


def live_then(service: Service, first: list[dict[str, Any]], *later: list[dict[str, Any]]) -> list[int]:
    """The school year: the first version built and activated (term 1), then later versions saved and built (term 2).
    Readers see the first throughout: it is active."""
    (v1,) = built(service, first)
    assert activate(service, v1) == v1
    return [v1, *built(service, *later)]


# -- A2: what refuses an activation -------------------------------------------------------------------------------


def test_refused_when_a_loaded_row_would_be_rejected(service: Service) -> None:
    service.add_rows(DS, raw({7: {"Marks": "AB"}}))
    v1, v2 = live_then(service, [ROLL, marks("text")], [ROLL, marks("integer")])

    problem = refused(service, v2)

    assert (status_of(problem), problem.code) == (409, "activation_loses_rows")
    assert problem.extra["rows_lost"] == 1
    assert problem.extra["rows"] == [
        {"source_file": "test.csv", "source_row": 7, "column": "Marks", "reason": "cannot_convert"}
    ]
    assert "would drop a row that version 1 loads" in problem.detail
    assert active(service) == v1
    assert stack(service) == [v1]


def test_refused_when_a_numeric_total_changes(service: Service) -> None:
    """A meaning swap, approved by a person as `other`: both sums change, and the refusal names marks first."""
    service.add_rows(DS, raw())
    swapped = [ROLL, marks("integer", "Marks", "max_marks"), marks("integer", "Max", "marks")]
    v1, v2 = live_then(service, [ROLL, marks("integer"), MAX], swapped)

    problem = refused(service, v2)

    assert problem.code == "activation_changes_totals"
    assert problem.extra["rows_compared"] == ROWS
    first, second = problem.extra["totals"]
    assert (first["column"], first["active_sum"], first["new_sum"]) == ("marks", str(SUM_OF_MARKS), str(50 * ROWS))
    assert (second["column"], second["active_sum"], second["new_sum"]) == ("max_marks", str(50 * ROWS), "24500")
    assert first["students_changed"] == ROWS
    assert first["students"][:2] == [
        {"student_id": "0001", "active_total": "1", "new_total": "50"},
        {"student_id": "0002", "active_total": "2", "new_total": "50"},
    ]
    assert len(first["students"]) == 10
    assert f"the total of marks would change from {SUM_OF_MARKS} to {50 * ROWS}" in problem.detail
    assert "the totals of max_marks would change too (see totals)" in problem.detail
    assert "check the meaning and type of marks in version 2" in problem.detail
    assert active(service) == v1


def test_sums_are_exact_decimal_strings_without_trailing_zeros(service: Service) -> None:
    """999 marks of 10.00 and one of 0.5 sum to 9990.50: reported as 9990.5, never 9.9905E3. The comparison itself
    is numeric, so 9990.5 and 9990.50 are equal."""
    service.add_rows(DS, raw({i: {"Marks": "0.5" if i == 1 else "10.00"} for i in range(1, ROWS + 1)}))
    swapped = [ROLL, marks("decimal", "Marks", "max_marks"), marks("integer", "Max", "marks")]
    _, v2 = live_then(service, [ROLL, marks("decimal"), MAX], swapped)

    first, second = refused(service, v2).extra["totals"]

    assert (first["column"], first["active_sum"], first["new_sum"]) == ("marks", "9990.5", "50000")
    assert (second["column"], second["active_sum"], second["new_sum"]) == ("max_marks", "50000", "9990.5")
    assert first["students"][0] == {"student_id": "0001", "active_total": "0.5", "new_total": "50"}
    assert first["students"][1] == {"student_id": "0002", "active_total": "10", "new_total": "50"}


def test_refused_when_student_totals_change_but_the_sum_does_not(service: Service) -> None:
    """Students 0001 and 0002 swap ids in Alt: the column's sum holds, two students' totals don't (A2 rule 3)."""
    service.add_rows(DS, raw({1: {"Alt": "0002"}, 2: {"Alt": "0001"}}))
    _, v2 = live_then(service, [ROLL, marks("integer")], [ALT, marks("integer")])

    problem = refused(service, v2)

    assert problem.code == "activation_changes_totals"
    (totals,) = problem.extra["totals"]
    assert (totals["active_sum"], totals["new_sum"], totals["students_changed"]) == ("24500", "24500", 2)
    assert totals["students"] == [
        {"student_id": "0001", "active_total": "1", "new_total": "2"},
        {"student_id": "0002", "active_total": "2", "new_total": "1"},
    ]
    assert "the total of marks stays 24500" in problem.detail
    assert "2 students' totals would change" in problem.detail


def test_integer_to_decimal_keeps_totals_and_activates(service: Service) -> None:
    """Version 2 also loads the half mark version 1 rejected: that row isn't loaded by both, so it isn't compared."""
    service.add_rows(DS, raw({9: {"Marks": "12.5"}}))
    v1, v2 = live_then(service, [ROLL, marks("integer")], [ROLL, marks("decimal")])

    assert activate(service, v2) == v2
    assert stack(service) == [v1, v2]
    assert len(list(service.all_rows(DS))) == ROWS


# -- the first activation, and refusals: A19 ----------------------------------------------------------------------


def test_a_first_activation_compares_nothing_and_is_never_refused(service: Service) -> None:
    """Versions 1 and 2 are built and nothing is active, so readers see version 2 (the highest built), which loads
    row 7. Version 1 rejects row 7, but the contract compares only with an active version: activating version 1
    switches readers to it."""
    service.add_rows(DS, raw({7: {"Marks": "AB"}}))
    v1, v2 = built(service, [ROLL, marks("integer")], [ROLL, marks("text")])
    assert service.rows_page(DS)["version"] == v2

    assert activate(service, v1) == v1

    assert (active(service), stack(service)) == (v1, [v1])
    assert service.rows_page(DS)["version"] == v1
    assert view(service) == (["source_file", "source_row", "student_id", "marks"], ROWS - 1)


def test_rolling_back_a_first_activation_is_409(service: Service) -> None:
    """No version was active before the first activation, so there is nothing to roll back to, and nothing changes."""
    service.add_rows(DS, raw())
    _, v2 = built(service, [ROLL, marks("integer")], [ROLL, marks("decimal")])
    assert activate(service, v2) == v2

    with pytest.raises(ServiceError) as caught:
        rollback(service, v2)

    assert (status_of(caught.value), caught.value.code) == (409, "nothing_to_roll_back")
    assert f"No version of dataset 'marks' was active before version {v2}" in caught.value.detail
    assert (active(service), stack(service)) == (v2, [v2])


REFUSALS = {
    "activation_loses_rows": (raw({7: {"Marks": "AB"}}), [ROLL, marks("text")], [ROLL, marks("integer")]),
    "activation_changes_totals": (
        raw(),
        [ROLL, marks("integer"), MAX],
        [ROLL, marks("integer", "Marks", "max_marks"), marks("integer", "Max", "marks")],
    ),
}


@pytest.mark.parametrize("code", sorted(REFUSALS))
def test_a_refused_activation_changes_nothing(service: Service, code: str) -> None:
    """Whatever the refusal, the pointer, the stack, the view and what readers get are as they were before it."""
    rows, first, later = REFUSALS[code]
    service.add_rows(DS, rows)
    v1, v2 = live_then(service, first, later)
    before = (active(service), stack(service), view(service), service.rows_page(DS)["version"])

    assert refused(service, v2).code == code

    assert (active(service), stack(service), view(service), service.rows_page(DS)["version"]) == before
    assert before[:2] == (v1, [v1])


# -- row identity -------------------------------------------------------------------------------------------------


def duplicated(extra: dict[str, str]) -> list[tuple[str, int, dict[str, str]]]:
    """Rows 1..1000 of test.csv, and before them (so with a lower raw id) a second raw row 5."""
    return [("test.csv", 5, {"Roll": "1005", "Alt": "1005", "Max": "50", **extra})] + [
        ("test.csv", i, row) for i, row in enumerate(raw(), 1)
    ]


def test_a_repeated_file_and_row_loses_one_row_not_two(service: Service) -> None:
    """Two raw rows share (test.csv, 5); version 2 rejects the first. Matched on (file, row) alone, both of version
    1's row 5s would meet the rejected one: 2 lost. Numbered by raw id within the pair, exactly 1 is."""
    service.add_rows(DS, duplicated({"Marks": "AB"}))
    _, v2 = live_then(service, [ROLL, marks("text")], [ROLL, marks("integer")])

    problem = refused(service, v2)

    assert problem.extra["rows_lost"] == 1
    assert problem.extra["rows"] == [
        {"source_file": "test.csv", "source_row": 5, "column": "Marks", "reason": "cannot_convert"}
    ]


def test_a_repeated_file_and_row_neither_multiplies_rows_nor_doubles_sums(service: Service) -> None:
    service.add_rows(DS, duplicated({"Marks": "7"}))
    v1, v2 = built(service, [ROLL, marks("integer")], [ROLL, marks("decimal")])
    one, two = live_tables(dataset_id(service), v1), live_tables(dataset_id(service), v2)

    with service.conn.transaction():
        repo.pair_rows(service.conn, one, two)
        totals = repo.totals(service.conn, one, two, Meaning.MARKS, by_student=True)

    assert totals.rows == ROWS + 1  # a cross product would give ROWS + 3
    assert totals.active_sum == totals.new_sum == str(SUM_OF_MARKS + 7)
    assert not totals.changed
    activate(service, v1)
    assert activate(service, v2) == v2


# -- builds: fresh, stale, waited for, failed -----------------------------------------------------------------------


def test_an_unbuilt_version_is_built_then_activated(fast: Service, started: Callable[..., Worker]) -> None:
    fast.add_rows(DS, raw())
    v1 = fast.save_version(DS, [ROLL, marks("integer")])
    started(fast)

    assert activate(fast, v1) == v1
    assert [status for _, status in jobs_of(fast, v1)] == ["succeeded"]


def test_a_stale_build_is_rebuilt_before_activating(fast: Service, started: Callable[..., Worker]) -> None:
    """A raw row arrived after version 2 was built: its build no longer matches the raw fingerprint (A18)."""
    fast.add_rows(DS, raw())
    _, v2 = live_then(fast, [ROLL, marks("integer")], [ROLL, marks("decimal")])
    fast.add_rows(DS, [("late.csv", 1, {"Roll": "2001", "Alt": "2001", "Marks": "3", "Max": "50"})])
    started(fast)

    assert activate(fast, v2) == v2

    assert [status for _, status in jobs_of(fast, v2)] == ["succeeded", "succeeded"]
    record = repo.build_of(fast.conn, GV, dataset_id(fast), v2)
    assert record is not None
    assert record.raw_count == ROWS + 1
    assert len(list(fast.all_rows(DS))) == ROWS + 1


def test_timeout_answers_503_and_a_retry_switches(service: Service) -> None:
    """No worker runs: activate queues the build, waits, and gives up with a 503. Retrying before the build runs finds
    the same job (no second build); once it has run, a retry switches."""
    service.add_rows(DS, raw())
    (v1,) = built(service, [ROLL, marks("integer")])
    activate(service, v1)
    v2 = service.save_version(DS, [ROLL, marks("decimal")])

    first = refused(service, v2, activation_timeout_s=0.2)
    again = refused(service, v2, activation_timeout_s=0.2)

    assert (status_of(first), first.code, first.headers) == (503, "activation_timeout", {"Retry-After": "5"})
    assert first.extra["job_id"] == again.extra["job_id"] == jobs_of(service, v2)[0][0]
    assert len(jobs_of(service, v2)) == 1
    assert active(service) == v1
    service.run_next()
    assert activate(service, v2, activation_timeout_s=0.2) == v2


def test_a_failed_build_is_409_naming_the_job(
    fast: Service, started: Callable[..., Worker], monkeypatch: pytest.MonkeyPatch
) -> None:
    fast.add_rows(DS, raw())
    v1 = fast.save_version(DS, [ROLL, marks("integer")])

    def broken(*_args: object) -> None:
        raise RuntimeError("internal detail")

    monkeypatch.setattr(build_sql, "analyze", broken)
    started(fast)

    problem = refused(fast, v1)

    ((job_id, status),) = jobs_of(fast, v1)
    assert (status_of(problem), problem.code, status) == (409, "build_failed", "failed")
    assert problem.extra["job_id"] == job_id
    assert problem.extra["error"] == fast.job(job_id)["error"]
    assert "internal detail" not in problem.detail
    assert active(fast) is None


# -- the view for SQL consumers -----------------------------------------------------------------------------------


def test_the_view_follows_activate_rollback_and_a_rebuild_of_the_active_version(service: Service) -> None:
    service.add_rows(DS, raw())
    v1_columns = ["source_file", "source_row", "student_id", "marks"]
    v1, v2 = live_then(service, [ROLL, marks("integer")], [ROLL, marks("integer"), MAX])

    assert view(service) == (v1_columns, ROWS)
    activate(service, v2)
    assert view(service) == ([*v1_columns, "max_marks"], ROWS)
    assert rollback(service, v2) == v1
    assert view(service) == (v1_columns, ROWS)

    # Rebuilding the active version must replace the table the view reads: without dropping and recreating the view
    # in the swap, DROP TABLE would refuse (and CASCADE would remove the view).
    service.add_rows(DS, [("late.csv", 1, {"Roll": "2001", "Alt": "2001", "Marks": "3", "Max": "50"})])
    assert service.build(DS, v1)["status"] == "succeeded"
    assert view(service) == (v1_columns, ROWS + 1)


def test_a_prepared_select_star_must_be_prepared_again_after_the_views_columns_change(service: Service) -> None:
    """PostgreSQL won't let a prepared statement change its result type. A client that prepared SELECT * on the view
    under version 1 gets an error once the view has version 2's columns; a prepared statement that names its columns
    keeps working (api-notes section 16 tells SQL consumers so)."""
    service.add_rows(DS, raw())
    _, v2 = live_then(service, [ROLL, marks("integer")], [ROLL, marks("integer"), MAX])
    name = psycopg.sql.Identifier("clean", repo.current_view(dataset_id(service)))
    star = psycopg.sql.SQL("SELECT * FROM {}").format(name)
    named = psycopg.sql.SQL("SELECT source_file, source_row, student_id, marks FROM {}").format(name)
    with psycopg.connect(service.url, autocommit=True) as conn:
        conn.execute(star, prepare=True)
        conn.execute(named, prepare=True)
        activate(service, v2)

        with pytest.raises(psycopg.errors.FeatureNotSupported, match="cached plan must not change result type"):
            conn.execute(star, prepare=True)
        assert len(conn.execute(named, prepare=True).fetchall()) == ROWS
        with conn.cursor() as cur:
            cur.execute(star, prepare=False)
            assert [d.name for d in cur.description or ()][-1] == "max_marks"


def test_nothing_else_depends_on_a_clean_table(service: Service) -> None:
    """The view is the only object built on a clean table, so a rebuild of an inactive version never meets one."""
    service.add_rows(DS, raw())
    _, v2 = live_then(service, [ROLL, marks("integer")], [ROLL, marks("decimal")])

    assert service.build(DS, v2)["status"] == "succeeded"
    assert view(service)[1] == ROWS


# -- concurrency --------------------------------------------------------------------------------------------------


def test_an_activation_between_the_check_and_the_switch_is_checked_against(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Version 2 passes its check against version 1. Before it switches, version 3 is activated. Under the lock,
    version 2 finds the active version changed, checks again against version 3, and is refused: version 3 loads row
    7, which version 2 rejects. A18's re-check under the lock is "confirm nothing changed"."""
    service.add_rows(DS, raw({7: {"Marks": "AB"}}))
    v1, v2, v3 = live_then(service, [ROLL, marks("integer")], [ROLL, marks("decimal")], [ROLL, marks("text")])
    real = activation._compare
    raced: list[int] = []

    def compare_then_race(*args: Any) -> Any:
        compared = real(*args)
        if not raced:
            raced.append(0)  # first, so the activation below doesn't race again
            raced[0] = activate(service, v3)
        return compared

    monkeypatch.setattr(activation, "_compare", compare_then_race)

    problem = refused(service, v2)

    assert raced == [v3]
    assert problem.code == "activation_loses_rows"
    assert problem.extra["active_version"] == v3
    assert stack(service) == [v1, v3]


def test_an_activation_that_keeps_finding_changes_stops_at_its_deadline(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If every switch finds something changed (other activations and builds without end), activate must still answer
    by ACTIVATION_TIMEOUT_S, with the 503 that asks for a retry, instead of looping forever."""
    service.add_rows(DS, raw())
    _, v2 = live_then(service, [ROLL, marks("integer")], [ROLL, marks("decimal")])
    monkeypatch.setattr(activation, "_switch", lambda *_args: False)
    outcome: list[BaseException] = []

    def run() -> None:
        try:
            activate(service, v2, activation_timeout_s=0.3)
        except BaseException as error:
            outcome.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=10)

    assert not thread.is_alive(), "activate never gave up"
    (error,) = outcome
    assert isinstance(error, ServiceError)
    assert (status_of(error), error.code) == (503, "activation_timeout")
    assert "kept changing" in error.detail


@pytest.fixture
def three_versions(service: Service) -> tuple[Service, list[int]]:
    service.add_rows(DS, raw())
    return service, live_then(
        service, [ROLL, marks("integer")], [ROLL, marks("decimal")], [ROLL, marks("decimal"), MAX]
    )


def test_concurrent_activations_serialize_into_one_consistent_stack(three_versions: tuple[Service, list[int]]) -> None:
    service, (v1, v2, v3) = three_versions
    for _ in range(5):
        start = threading.Barrier(2)
        results: dict[int, int | BaseException] = {}

        def run(version: int, start: threading.Barrier = start, results: dict[int, Any] = results) -> None:
            start.wait()
            try:
                results[version] = activate(service, version)
            except BaseException as error:
                results[version] = error

        threads = [threading.Thread(target=run, args=(v,)) for v in (v2, v3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert results == {v2: v2, v3: v3}
        assert stack(service)[0] == v1
        assert sorted(stack(service)[1:]) == [v2, v3]
        top = stack(service)[-1]
        assert active(service) == top
        assert view(service)[0][-1] == ("max_marks" if top == v3 else "marks")
        below = stack(service)[-2]
        assert rollback(service, top) == below
        assert rollback(service, below) == v1
        assert stack(service) == [v1]
