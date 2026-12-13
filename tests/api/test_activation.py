"""POST .../activate and .../rollback through the API (bonus; A18, A19): shapes, the stack, errors in order, the
defaults readers get, and readers that never fail or mix versions while versions switch under them."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from tests.api.conftest import GV, SR, build, col, key_headers, problem, read, save_version

ROLL = col("Roll", "student_id", pid=True)
MARKS = col("Marks", "marks", "integer")
MAX = col("Max", "max_marks", "integer")
HOUSE = col("House", "house", empty=True)


def raw(n: int, bad: frozenset[int] = frozenset()) -> list[dict[str, str]]:
    return [
        {"Roll": f"{i:05d}", "Marks": "AB" if i in bad else str(i % 50), "Max": "50", "House": "Red"}
        for i in range(1, n + 1)
    ]


def act(client: TestClient, dataset: str, version: object, action: str = "activate", tenant: str = GV) -> Any:
    return client.post(
        f"/v1/tenants/{tenant}/datasets/{dataset}/versions/{version}/{action}", headers=key_headers(tenant)
    )


def ok(response: Any) -> int:
    assert response.status_code == 200, response.text
    version: int = response.json()["active_version"]
    return version


def built(client: TestClient, dataset: str, *designs: list[dict[str, Any]]) -> list[int]:
    versions = [save_version(client, dataset, design) for design in designs]
    for version in versions:
        assert build(client, dataset, version)["status"] == "succeeded"
    return versions


def log_entries(api_db: str, dataset: str) -> int:
    with psycopg.connect(api_db) as conn:
        row = conn.execute(
            "SELECT count(*) FROM activation_log l JOIN datasets d USING (dataset_id) WHERE d.tenant_id = %s"
            " AND d.name = %s",
            (GV, dataset),
        ).fetchone()
    assert row is not None
    return int(row[0])


# -- shape, no-op, build-if-needed --------------------------------------------------------------------------------


def test_activate_answers_exactly_the_dataset_and_the_active_version(
    client: TestClient, make_dataset: Callable[..., str]
) -> None:
    dataset = make_dataset(raw(20))
    (v1,) = built(client, dataset, [ROLL, MARKS])

    response = act(client, dataset, v1)

    assert response.status_code == 200
    assert response.json() == {"dataset": dataset, "active_version": v1}


def test_activating_the_active_version_is_a_no_op(
    client: TestClient, make_dataset: Callable[..., str], api_db: str
) -> None:
    dataset = make_dataset(raw(20))
    (v1,) = built(client, dataset, [ROLL, MARKS])
    ok(act(client, dataset, v1))

    assert ok(act(client, dataset, v1)) == v1
    assert log_entries(api_db, dataset) == 1


def test_an_unbuilt_version_is_built_then_activated(client: TestClient, make_dataset: Callable[..., str]) -> None:
    dataset = make_dataset(raw(20))
    v1 = save_version(client, dataset, [ROLL, MARKS])
    assert read(client, dataset).status_code == 409  # nothing built yet

    assert ok(act(client, dataset, v1)) == v1

    page = read(client, dataset).json()
    assert (page["version"], len(page["rows"])) == (v1, 20)


def test_a_refusal_says_why_with_its_evidence(client: TestClient, make_dataset: Callable[..., str]) -> None:
    dataset = make_dataset(raw(1000, bad=frozenset({7})))
    v1, v2 = built(client, dataset, [ROLL, col("Marks", "marks")], [ROLL, MARKS])
    ok(act(client, dataset, v1))

    body = problem(act(client, dataset, v2), 409, "activation_loses_rows")

    assert body["rows_lost"] == 1
    assert body["rows"] == [{"source_file": "test.csv", "source_row": 7, "column": "Marks", "reason": "cannot_convert"}]
    assert read(client, dataset).json()["version"] == v1


# -- errors, in order ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["activate", "rollback"])
def test_an_unknown_dataset_or_version_is_404(
    client: TestClient, make_dataset: Callable[..., str], action: str
) -> None:
    dataset = make_dataset(raw(5))
    (v1,) = built(client, dataset, [ROLL, MARKS])

    unknown_version = problem(act(client, dataset, v1 + 1, action), 404, "not_found")
    unknown_dataset = problem(act(client, dataset + "_none", 1, action), 404, "not_found")

    assert f"has no version {v1 + 1}" in unknown_version["detail"]
    assert "has no version 1" in unknown_dataset["detail"]


@pytest.mark.parametrize("action", ["activate", "rollback"])
def test_a_version_that_is_not_an_integer_is_422_as_in_version_detail(
    client: TestClient, make_dataset: Callable[..., str], action: str
) -> None:
    dataset = make_dataset(raw(5))
    detail = problem(
        client.get(f"/v1/tenants/{GV}/datasets/{dataset}/versions/one", headers=key_headers(GV)), 422, "invalid_request"
    )

    body = problem(act(client, dataset, "one", action), 422, "invalid_request")

    assert body["errors"] == detail["errors"] == [{"path": "path.version", "message": body["errors"][0]["message"]}]


@pytest.mark.parametrize("action", ["activate", "rollback"])
def test_the_order_is_401_then_404_then_422_then_404_then_409(
    client: TestClient, make_dataset: Callable[..., str], action: str
) -> None:
    dataset = make_dataset(raw(5))
    (v1,) = built(client, dataset, [ROLL, MARKS])
    path = f"/v1/tenants/{{tenant}}/datasets/{{dataset}}/versions/{{version}}/{action}"

    def post(tenant: str, name: str, version: object, key: str | None = GV) -> Any:
        headers = key_headers(key) if key else {}
        return client.post(path.format(tenant=tenant, dataset=name, version=version), headers=headers)

    problem(post(GV, dataset, "one", key=None), 401, "unauthorized")
    problem(post(SR, dataset, "one"), 404, "not_found")  # another group's path, before the 422
    problem(post(GV, dataset + "_none", "one"), 422, "invalid_request")  # before the unknown dataset
    problem(post(GV, dataset + "_none", v1), 404, "not_found")
    if action == "rollback":
        problem(post(GV, dataset, v1), 409, "not_active")


# -- the stack ----------------------------------------------------------------------------------------------------


@pytest.fixture
def three(client: TestClient, make_dataset: Callable[..., str]) -> tuple[str, list[int]]:
    dataset = make_dataset(raw(30))
    return dataset, built(client, dataset, [ROLL, MARKS], [ROLL, col("Marks", "marks", "decimal")], [ROLL, MARKS, MAX])


def test_rollback_walks_back_down_the_stack(client: TestClient, three: tuple[str, list[int]]) -> None:
    dataset, (v1, v2, v3) = three
    assert [ok(act(client, dataset, v)) for v in (v1, v2, v3)] == [v1, v2, v3]

    assert ok(act(client, dataset, v3, "rollback")) == v2
    assert read(client, dataset).json()["version"] == v2
    assert ok(act(client, dataset, v2, "rollback")) == v1
    assert read(client, dataset).json()["version"] == v1


def test_rollback_with_nothing_below_is_409(client: TestClient, make_dataset: Callable[..., str]) -> None:
    """No version was active before the first activation, so it has nothing below it."""
    dataset = make_dataset(raw(20))
    v1 = save_version(client, dataset, [ROLL, MARKS])
    ok(act(client, dataset, v1))  # builds it

    body = problem(act(client, dataset, v1, "rollback"), 409, "nothing_to_roll_back")

    assert f"No version of dataset {dataset!r} was active before version {v1}" in body["detail"]
    assert read(client, dataset).json()["version"] == v1


def test_a_first_activation_is_never_refused_and_cannot_be_rolled_back(
    client: TestClient, make_dataset: Callable[..., str]
) -> None:
    """Versions 1 and 2 built, nothing active: readers see version 2, which loads row 7. Version 1 rejects row 7, but
    the contract compares only with an active version, so activating version 1 is a 200. Nothing was active before
    it, so rolling it back is a 409, and readers stay on version 1."""
    dataset = make_dataset(raw(1_000, bad=frozenset({7})))
    v1, v2 = built(client, dataset, [ROLL, MARKS], [ROLL, col("Marks", "marks")])
    assert read(client, dataset).json()["version"] == v2

    assert ok(act(client, dataset, v1)) == v1
    problem(act(client, dataset, v1, "rollback"), 409, "nothing_to_roll_back")

    page = read(client, dataset, limit=10).json()
    assert page["version"] == v1
    assert [row["source_row"] for row in page["rows"]] == [1, 2, 3, 4, 5, 6, 8, 9, 10, 11]


def test_rollback_of_a_version_that_is_not_active_is_409(client: TestClient, three: tuple[str, list[int]]) -> None:
    dataset, (v1, v2, v3) = three
    nothing_yet = problem(act(client, dataset, v1, "rollback"), 409, "not_active")
    ok(act(client, dataset, v1))
    ok(act(client, dataset, v2))

    below = problem(act(client, dataset, v1, "rollback"), 409, "not_active")
    never = problem(act(client, dataset, v3, "rollback"), 409, "not_active")

    assert "no version is active" in nothing_yet["detail"]
    assert nothing_yet["active_version"] is None
    assert below["active_version"] == never["active_version"] == v2
    assert f"version {v2} is" in below["detail"]


# -- the school year, with readers throughout ---------------------------------------------------------------------


def wait_until(condition: Callable[[], bool], what: str, timeout_s: float = 60) -> None:
    """Poll until `condition` holds, instead of sleeping a fixed time: the test waits as long as the readers need
    (no more on a fast machine, enough on a slow one), and fails naming what never happened."""
    deadline = time.monotonic() + timeout_s
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"waited {timeout_s} s for {what}")
        time.sleep(0.01)


@dataclass
class Page:
    started: float
    finished: float
    version: int
    first: bool  # the first page of a scan: later pages follow their cursor's version, as they must


def test_a_term_2_version_activates_and_rolls_back_to_term_1_with_readers_throughout(
    client: TestClient, make_dataset: Callable[..., str], api_db: str
) -> None:
    """Version 1 built and activated in term 1; version 2 approved in term 2 but not built. Activating version 2
    builds it, checks it against version 1 and switches; rolling it back returns readers to version 1, which has
    nothing below it. Two readers page /rows the whole time: no errors, no mixed scans, version 1 until the switch,
    version 2 until the rollback, then version 1."""
    dataset = make_dataset(raw(1_000))
    (v1,) = built(client, dataset, [ROLL, MARKS])
    assert ok(act(client, dataset, v1)) == v1
    v2 = save_version(client, dataset, [ROLL, MARKS, MAX])
    keys = {v1: {"source_file", "source_row", "student_id", "marks"}}
    keys[v2] = keys[v1] | {"max_marks"}
    pages: list[Page] = []
    errors: list[str] = []
    stop = threading.Event()

    def reader() -> None:
        while not stop.is_set():
            cursor, version, seen = None, None, 0
            while True:
                started = time.time()
                response = read(client, dataset, limit=100, cursor=cursor)
                if response.status_code != 200:
                    errors.append(f"{response.status_code}: {response.text[:200]}")
                    return
                body = response.json()
                pages.append(Page(started, time.time(), body["version"], cursor is None))
                version = body["version"] if version is None else version
                if body["version"] != version or any(set(row) != keys[version] for row in body["rows"]):
                    errors.append(f"a scan of version {version} got a page of {body['version']}")
                    return
                seen += len(body["rows"])
                cursor = body["next_cursor"]
                if cursor is None:
                    break
            if seen != 1_000:
                errors.append(f"a scan of version {version} saw {seen} rows")

    threads = [threading.Thread(target=reader) for _ in range(2)]
    for thread in threads:
        thread.start()
    try:
        wait_until(lambda: bool(pages or errors), "a page of version 1")
        activate_started = time.time()
        assert ok(act(client, dataset, v2)) == v2
        activated = time.time()
        wait_until(
            lambda: bool(errors) or any(p.first and p.started > activated for p in list(pages)), "a scan after it"
        )
        rollback_started = time.time()
        assert ok(act(client, dataset, v2, "rollback")) == v1
        rolled_back = time.time()
        wait_until(
            lambda: bool(errors) or any(p.first and p.started > rolled_back for p in list(pages)), "a scan after"
        )
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=30)

    with psycopg.connect(api_db) as conn:
        row = conn.execute(
            "SELECT extract(epoch FROM l.activated_at) FROM activation_log l JOIN datasets d USING (dataset_id)"
            " WHERE d.tenant_id = %s AND d.name = %s AND l.version = %s",
            (GV, dataset, v2),
        ).fetchone()
    assert row is not None
    switched = float(row[0])  # when the switch's transaction began: no reader can have seen version 2 before it

    def versions(keep: Callable[[Page], bool]) -> set[int]:
        return {page.version for page in pages if keep(page)}

    assert errors == []
    assert versions(lambda p: p.finished < activate_started) == {v1}
    assert versions(lambda p: p.finished < switched) == {v1}  # the build finished before the switch: still v1
    assert versions(lambda p: p.first and activated < p.started and p.finished < rollback_started) == {v2}
    assert versions(lambda p: p.first and p.started > rolled_back) == {v1}
    problem(act(client, dataset, v1, "rollback"), 409, "nothing_to_roll_back")


# -- what readers get by default ----------------------------------------------------------------------------------


def test_reads_default_to_the_active_version_not_the_highest_built(
    client: TestClient, make_dataset: Callable[..., str]
) -> None:
    dataset = make_dataset(raw(10))
    v1, v2 = built(client, dataset, [ROLL, MARKS], [ROLL, MARKS, HOUSE])
    assert read(client, dataset).json()["version"] == v2  # nothing active: the highest built

    ok(act(client, dataset, v1))

    assert read(client, dataset).json()["version"] == v1
    joins = f"/v1/tenants/{GV}/joins/check"

    def join(column: str, version: int | None = None) -> Any:
        side = {"dataset": dataset, "column": column} | ({"version": version} if version else {})
        return client.post(joins, json={"left": side, "right": side}, headers=key_headers(GV))

    house_by_default = problem(join("house"), 422, "invalid_join")
    assert f"left: version {v1} of dataset {dataset!r} has no column with meaning 'house'" in house_by_default["detail"]
    assert join("house", v2).status_code == 200
    assert join("student_id").json()["decision"] == "safe"


# -- the headline: readers while versions switch ------------------------------------------------------------------

ROWS = 2_000
PAGE = 50
CYCLES = 5
API_READERS = 4


@dataclass
class Tally:
    requests: int = 0
    pages: int = 0
    scans: dict[int, int] = field(default_factory=dict)
    view_reads: dict[int, int] = field(default_factory=dict)
    switches: int = 0
    straddled: int = 0
    errors: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def error(self, what: str) -> None:
        with self.lock:
            self.errors.append(what)


def test_readers_never_fail_or_mix_versions_while_versions_switch(
    client: TestClient, make_dataset: Callable[..., str], api_db: str
) -> None:
    """4 API readers page /rows with no version and 2 SQL readers select from clean.d{id}_current, without pause, while
    version 2 (version 1 plus one column) is activated and rolled back 5 times. Every page's keys must be exactly its
    version's design; a scan that starts in a version ends in it, with every row once; nothing fails."""
    dataset = make_dataset(raw(ROWS))
    v1, v2 = built(client, dataset, [ROLL, MARKS], [ROLL, MARKS, MAX])
    keys = {
        v1: {"source_file", "source_row", "student_id", "marks"},
        v2: {"source_file", "source_row", "student_id", "marks", "max_marks"},
    }
    view_columns = {
        v1: ["source_file", "source_row", "student_id", "marks"],
        v2: ["source_file", "source_row", "student_id", "marks", "max_marks"],
    }
    every_row = {("test.csv", i) for i in range(1, ROWS + 1)}
    ok(act(client, dataset, v1))
    with psycopg.connect(api_db) as conn:
        found = conn.execute("SELECT dataset_id FROM datasets WHERE tenant_id = %s AND name = %s", (GV, dataset))
        row = found.fetchone()
    assert row is not None
    view = sql.Identifier("clean", f"d{int(row[0])}_current")
    tally, stop = Tally(), threading.Event()

    def scan() -> None:
        switches_before = tally.switches
        seen: list[tuple[str, int]] = []
        version, cursor = None, None
        while True:
            response = read(client, dataset, limit=PAGE, cursor=cursor)
            with tally.lock:
                tally.requests += 1
            if response.status_code != 200:
                tally.error(f"{response.status_code}: {response.text[:200]}")
                return
            page = response.json()
            version = page["version"] if version is None else version
            if page["version"] != version:
                tally.error(f"a scan in version {version} got a page of version {page['version']}")
                return
            bad = [r for r in page["rows"] if set(r) != keys[version]]
            if bad:
                tally.error(f"version {version}: a row with keys {sorted(bad[0])}")
                return
            seen += [(r["source_file"], r["source_row"]) for r in page["rows"]]
            with tally.lock:
                tally.pages += 1
            cursor = page["next_cursor"]
            if cursor is None:
                break
        if len(seen) != ROWS or set(seen) != every_row:
            tally.error(f"a scan of version {version} saw {len(seen)} rows, {len(set(seen))} distinct")
            return
        with tally.lock:
            tally.scans[version] = tally.scans.get(version, 0) + 1
            tally.straddled += tally.switches != switches_before  # a switch happened while this scan ran

    def api_reader() -> None:
        while not stop.is_set():
            try:
                scan()
            except Exception as error:
                tally.error(f"{type(error).__name__}: {error}")

    def view_reader(prepared: bool) -> None:
        """SELECT * unprepared: its columns follow the version. A prepared statement must name its columns: a prepared
        SELECT * can't change its result type (api-notes section 16; tests/db/test_activation.py pins it)."""
        columns = sql.SQL(", ").join(map(sql.Identifier, view_columns[v1])) if prepared else sql.SQL("*")
        query = sql.SQL("SELECT {} FROM {}").format(columns, view)
        with psycopg.connect(api_db, autocommit=True) as conn:
            while not stop.is_set():
                try:
                    with conn.cursor() as cur:
                        cur.execute(query, prepare=prepared)
                        names = [d.name for d in cur.description or ()]
                        count = len(cur.fetchall())
                    version = next((v for v, c in view_columns.items() if c == names), None)
                    if version is None or count != ROWS:
                        tally.error(f"the view had columns {names} and {count} rows")
                        continue
                    key = 0 if prepared else version  # 0: the prepared reader, whose columns are v1's throughout
                    with tally.lock:
                        tally.view_reads[key] = tally.view_reads.get(key, 0) + 1
                except Exception as error:
                    tally.error(f"view: {type(error).__name__}: {error}")

    threads = [threading.Thread(target=api_reader) for _ in range(API_READERS)]
    threads += [threading.Thread(target=view_reader, args=(prepared,)) for prepared in (False, True)]
    for thread in threads:
        thread.start()

    def read_in(version: int) -> None:
        """Wait until, since now, a whole API scan of `version` finished and both view readers read it again."""
        scans, views, prepared = (
            tally.scans.get(version, 0),
            tally.view_reads.get(version, 0),
            tally.view_reads.get(0, 0),
        )
        wait_until(
            lambda: (
                bool(tally.errors)
                or (
                    tally.scans.get(version, 0) > scans
                    and tally.view_reads.get(version, 0) > views
                    and tally.view_reads.get(0, 0) > prepared
                )
            ),
            f"a scan and view reads of version {version}",
        )

    try:
        read_in(v1)
        for _ in range(CYCLES):
            assert ok(act(client, dataset, v2)) == v2
            tally.switches += 1
            read_in(v2)
            assert ok(act(client, dataset, v2, "rollback")) == v1
            tally.switches += 1
            read_in(v1)
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=60)

    print(  # noqa: T201  (the numbers the phase summary reports; shown with -s or -rP)
        f"\nconcurrency: {tally.requests} requests, {tally.pages} pages, scans by version {tally.scans}, "
        f"view reads by version {tally.view_reads} (0: prepared), {tally.switches} switches, {tally.straddled} scans "
        f"straddled a switch, {len(tally.errors)} errors"
    )
    assert tally.errors == []
    assert tally.switches == 2 * CYCLES
    assert tally.straddled > 0  # scans did cross switches, and still stayed in their version
    assert tally.scans.get(v1, 0) > 0 and tally.scans.get(v2, 0) > 0  # noqa: PT018  (both versions were read)
    assert tally.view_reads.get(v1, 0) > 0 and tally.view_reads.get(v2, 0) > 0  # noqa: PT018
    assert tally.view_reads.get(0, 0) > 0  # the prepared reader read through every switch
