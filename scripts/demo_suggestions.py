"""make demo: every trap in the seed, caught, on a throwaway database.

    make demo

It never touches the database in DATABASE_URL. It connects to the server's maintenance database ("postgres") only to
create a fresh database named schoolsync_demo, migrates it, loads the term 1 seed, and starts `python -m app` against
it on a free port (as scripts/run_public_tests.py does). At the end, whatever happened, it stops that server and drops
schoolsync_demo. The role in DATABASE_URL needs CREATEDB.

Term 1: all eight suggestions exactly as the AI wrote them. For each it prints the decision, the change type and every
failing check with its numbers. For one that needs a person, it first shows that approving it as written is refused
(409) when a data check fails, then approves it with the public kit's TERM1_FIXES (read from tests/public/conftest.py).
Then it builds every saved version and runs both join checks.

Term 2: it loads the term 2 seed and sends the four term 2 suggestions. Those that need a person and whose data allows
it are approved; Sunrise attendance, whose ID without Att_Date repeats, is refused as written and approved with
Att_Date back in the ID. Then it builds every resulting version and runs the joins again.

Bonus, on green_valley. In term 1, exam_marks v1 is activated once built: nothing was active, so nothing is compared
(the contract's rule). In term 2, exam_marks v2 (Marks integer -> decimal) is activated instead of built: activate
builds v2, compares it with the active v1 (equal totals over the rows both load) and switches. After term 2: a version
that swaps the meanings of Marks and Max_Marks (approved by a person as `other`) is refused, naming both sums;
rolling back v2 returns readers to v1; rolling back v1 is refused (no version was active before it). Then attendance
with Date as text is activated first (nothing active, nothing compared), and activating the date version after it is
refused, listing 10 of the 125 rows it would drop.

Every trap gets one line on why it matters. The run is written to docs/demo-output.md: one table per term, the joins,
the bonus, and the timings.
"""

from __future__ import annotations

import ast
import json
import os
import signal
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Final, NoReturn
from urllib.parse import urlsplit, urlunsplit

import httpx
import psycopg
from psycopg import sql

from app.domain.decisions import DATA_CHECKS
from scripts import testdb
from scripts.dotenv_run import environment_with_dotenv
from scripts.run_public_tests import RunnerError, temporary_server

ROOT = Path(__file__).resolve().parents[1]
DEMO_DATABASE: Final = "schoolsync_demo"
OUTPUT: Final = ROOT / "docs" / "demo-output.md"
APPROVER: Final = "demo"

TERM1: Final = [
    "green_valley_classes",
    "green_valley_students",
    "green_valley_attendance",
    "green_valley_exam_marks",
    "sunrise_classes",
    "sunrise_students",
    "sunrise_attendance",
    "sunrise_exam_marks",
]
TERM2: Final = ["green_valley_students", "green_valley_exam_marks", "sunrise_students", "sunrise_attendance"]
TERM2_FIXES: Final = {("sunrise", "attendance"): [{"source_name": "Att_Date", "part_of_id": True}]}
JOINS: Final = [("green_valley", "exam_marks", "students"), ("sunrise", "exam_marks", "students")]
DATA_CHECK_NAMES: Final = frozenset(check.value for check in DATA_CHECKS)


def term1_fixes() -> dict[tuple[str, str], list[dict[str, Any]]]:
    """TERM1_FIXES from tests/public/conftest.py, read rather than copied (the public kit stays the source)."""
    tree = ast.parse((ROOT / "tests" / "public" / "conftest.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "TERM1_FIXES" for t in node.targets):
            fixes: dict[tuple[str, str], list[dict[str, Any]]] = ast.literal_eval(node.value)
            return fixes
    raise RunnerError("TERM1_FIXES not found in tests/public/conftest.py")


# -- what each trap means ---------------------------------------------------------------------------------------


def failed(result: dict[str, Any], check: str, column: str | None = None) -> int:
    return sum(c["failed"] for c in result["checks"] if c["check"] == check and c["column"] == column)


def checked(result: dict[str, Any], check: str, column: str | None = None) -> int:
    return sum(c["checked"] for c in result["checks"] if c["check"] == check and c["column"] == column)


Why = Callable[[dict[str, Any], dict[str, Any]], str]


def date_format(body: dict[str, Any], column: str) -> str:
    return str(next(c.get("format") for c in body["columns"] if c["source_name"] == column))


WHY: Final[dict[tuple[int, str, str], Why]] = {
    (1, "green_valley", "students"): lambda r, _body: (
        f"Roll_No as an integer would turn 000417 into 417 in all {failed(r, 'leading_zeros', 'Roll_No'):,} rows "
        f"and break joins. And Roll_No alone repeats ({failed(r, 'id_unique'):,} row): roll 000417 appears twice in "
        "students (sections A and C, everything else identical). The kit's fix (Section in the ID) loads both rows, "
        "so the duplicate survives the build, and the join check is what catches it. Which section is right is a "
        "question for the school; we never delete or merge source rows."
    ),
    (1, "green_valley", "attendance"): lambda r, _body: (
        f"{failed(r, 'type_cast', 'Date'):,} of {checked(r, 'type_cast', 'Date'):,} dates don't parse: under the "
        "0.1% bar, so the version is approved, and the build sets those rows aside at /rejected instead of loading "
        "a wrong date."
    ),
    (1, "green_valley", "exam_marks"): lambda r, _body: (
        f'{failed(r, "type_cast", "Marks"):,} Marks are "AB" (absent), over the 0.1% bar: as numbers they can\'t '
        'load, and as 0 they would drag every average down. Declared empty, they stay "no mark". The ID needs '
        "Subject and Exam, or a student's second mark collides with the first."
    ),
    (1, "sunrise", "classes"): lambda r, _body: (
        f"Std as an integer can't hold LKG and UKG ({failed(r, 'type_cast', 'Std'):,} of "
        f"{checked(r, 'type_cast', 'Std'):,} classes): they would vanish from the clean table. As text they stay."
    ),
    (1, "sunrise", "exam_marks"): lambda r, body: (
        f"Every one of the {checked(r, 'date_ambiguous', 'Exam_Date'):,} exam dates reads both as day/month and "
        "month/day, so nothing in the data settles the order: a person must, and here accepts the AI's "
        f"{date_format(body, 'Exam_Date')}; a wrong guess would move exams by months without an error. And "
        f"{failed(r, 'not_empty', 'Score'):,} scores are blank: marked required, those rows would be rejected; "
        'allowed empty, they load as "no score", not 0.'
    ),
    (2, "green_valley", "exam_marks"): lambda r, _body: (
        "Marks from integer to decimal keeps every old value and admits half marks: type_widened needs no person."
    ),
    (2, "green_valley", "students"): lambda r, _body: (
        "A new optional column (House) changes nothing that exists: column_added needs no person."
    ),
    (2, "sunrise", "students"): lambda r, _body: (
        "DOB could not be empty, and dropping it loses data reports may rely on: column_removed of a required "
        "column always waits for a person. Here the person approves it (the public test's own flow). Declining is "
        "simply not approving: the suggestion stays needs_review and students stays at version 1."
    ),
    (2, "sunrise", "attendance"): lambda r, _body: (
        f"Without Att_Date in the ID, {failed(r, 'id_unique'):,} of {checked(r, 'id_unique'):,} attendance rows "
        "repeat an earlier row (the same student, another day): an ID change needs a person, and the data refuses "
        "it until the date is back in the ID."
    ),
}
JOIN_WHY: Final = {
    "green_valley": (
        "Roll 000417 appears twice in students (sections A and C, everything else identical); its 10 marks (15 after "
        "term 2) belong to one student, so joining on Roll_No would count them twice: unsafe."
    ),
    "sunrise": "Many marks per student, every one finds its student, and no student repeats: safe.",
}


# -- the demo database and the API -----------------------------------------------------------------------------


def with_database(url: str, name: str) -> str:
    """DATABASE_URL with another database name: same server, user and options."""
    parts = urlsplit(url)
    if not parts.scheme.startswith("postgres"):
        raise RunnerError("DATABASE_URL must be a postgresql:// URL")
    return urlunsplit(parts._replace(path=f"/{name}"))


@contextmanager
def throwaway_database(main_url: str) -> Iterator[str]:
    """A new, empty schoolsync_demo on DATABASE_URL's server; dropped again at the end, whatever happened."""
    if urlsplit(main_url).path.strip("/") == DEMO_DATABASE:
        raise RunnerError(f"DATABASE_URL already names {DEMO_DATABASE}; the demo needs a database of its own")
    admin = with_database(main_url, "postgres")
    name = sql.Identifier(DEMO_DATABASE)

    def drop(conn: psycopg.Connection) -> None:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name))

    with psycopg.connect(admin, autocommit=True) as conn:
        drop(conn)
        conn.execute(sql.SQL("CREATE DATABASE {}").format(name))
    try:
        yield with_database(main_url, DEMO_DATABASE)
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            drop(conn)


class Api:
    """One school group's view of the temporary server."""

    def __init__(self, base_url: str, tenant: str, key: str) -> None:
        self.tenant = tenant
        self.http = httpx.Client(base_url=f"{base_url}/v1/tenants/{tenant}", headers={"X-Api-Key": key}, timeout=300)

    def post(self, path: str, body: object) -> httpx.Response:
        return self.http.post(path, json=body)

    def build(self, dataset: str, version: int) -> tuple[dict[str, Any], float]:
        started = time.perf_counter()
        response = self.post(f"/datasets/{dataset}/builds", {"version": version})
        if response.status_code != 202:
            raise RunnerError(f"building {self.tenant} {dataset} v{version}: {response.status_code} {response.text}")
        job_id = response.json()["job_id"]
        while True:
            job: dict[str, Any] = self.http.get(f"/jobs/{job_id}").json()
            if job["status"] in ("succeeded", "failed"):
                break
            time.sleep(0.05)
        if job["status"] != "succeeded":
            raise RunnerError(f"the build of {self.tenant} {dataset} v{version} failed: {job['error']}")
        return job, time.perf_counter() - started

    def act(self, dataset: str, version: int, action: str, status: int) -> tuple[dict[str, Any], float]:
        """POST .../versions/{version}/activate or /rollback, which must answer `status`; the body and the seconds."""
        started = time.perf_counter()
        response = self.http.post(f"/datasets/{dataset}/versions/{version}/{action}")
        if response.status_code != status:
            raise RunnerError(f"{action} {self.tenant} {dataset} v{version}: {response.status_code} {response.text}")
        body: dict[str, Any] = response.json()
        return body, time.perf_counter() - started

    def readers_see(self, dataset: str) -> int:
        """The version GET /rows reads when the client names none."""
        response = self.http.get(f"/datasets/{dataset}/rows", params={"limit": 1})
        if response.status_code != 200:
            raise RunnerError(f"reading {self.tenant} {dataset}: {response.status_code} {response.text}")
        return int(response.json()["version"])

    def rows(self, dataset: str, version: int) -> dict[tuple[str, int], dict[str, Any]]:
        """Every row of a version, page by page, keyed by (source_file, source_row)."""
        found: dict[tuple[str, int], dict[str, Any]] = {}
        params: dict[str, Any] = {"version": version, "limit": 1000}
        while True:
            response = self.http.get(f"/datasets/{dataset}/rows", params=params)
            if response.status_code != 200:
                raise RunnerError(f"reading {self.tenant} {dataset} v{version}: {response.status_code}")
            page = response.json()
            found.update({(row["source_file"], row["source_row"]): row for row in page["rows"]})
            if page["next_cursor"] is None:
                return found
            params["cursor"] = page["next_cursor"]

    def approved_version(self, body: dict[str, Any]) -> tuple[dict[str, Any], int]:
        """Suggest, approve as written when a person is needed; the suggestion's result and the saved version."""
        response = self.post("/suggestions", body)
        if response.status_code != 201:
            raise RunnerError(f"suggesting {self.tenant} {body['dataset']}: {response.status_code} {response.text}")
        result: dict[str, Any] = response.json()
        if result["decision"] == "approved":
            return result, int(result["version"])
        approved = self.post(f"/suggestions/{result['suggestion_id']}/approve", {"approved_by": APPROVER})
        if approved.status_code != 200:
            raise RunnerError(f"approving {self.tenant} {body['dataset']}: {approved.status_code} {approved.text}")
        return result, int(approved.json()["version"])


# -- one suggestion's story -------------------------------------------------------------------------------------


@dataclass
class Story:
    term: int
    tenant: str
    dataset: str
    decision: str = ""
    change_type: str | None = None
    failing: list[str] = field(default_factory=list)
    within_bar: list[str] = field(default_factory=list)
    as_written: str = ""
    fix: str = ""
    version: int | None = None
    final_change: str | None = None
    build: str = ""
    build_s: float = 0.0
    why: str = ""
    check_s: float = 0.0


def describe_check(check: dict[str, Any]) -> str:
    where = f" {check['column']}" if check["column"] else ""
    rows = ""
    if check["sample_rows"] and check["failed"] <= 3:
        files: dict[str, list[str]] = {}
        for sample in check["sample_rows"]:
            files.setdefault(sample["source_file"], []).append(str(sample["source_row"]))
        rows = ", " + "; ".join(
            f"{name} {'row' if len(numbers) == 1 else 'rows'} {', '.join(numbers)}" for name, numbers in files.items()
        )
    return f"{check['check']}{where} {check['failed']:,} of {check['checked']:,}{rows}"


def describe_fix(overrides: list[dict[str, Any]]) -> str:
    parts = []
    for override in overrides:
        changes = ", ".join(f"{key} {json.dumps(value)}" for key, value in override.items() if key != "source_name")
        parts.append(f"{override['source_name']}: {changes}")
    return "; ".join(parts)


def suggest_and_settle(api: Api, story: Story, body: dict[str, Any], fixes: list[dict[str, Any]]) -> None:
    started = time.perf_counter()
    response = api.post("/suggestions", body)
    story.check_s = time.perf_counter() - started
    if response.status_code != 201:
        raise RunnerError(f"suggesting {story.tenant} {story.dataset}: {response.status_code} {response.text}")
    result = response.json()
    story.decision, story.change_type = result["decision"], result["change_type"]
    story.failing = [describe_check(c) for c in result["checks"] if not c["passed"]]
    story.within_bar = [
        describe_check(c) for c in result["checks"] if c["passed"] and c["failed"] and c["check"] == "type_cast"
    ]
    why = WHY.get((story.term, story.tenant, story.dataset))
    story.why = why(result, body) if why else ""
    if result["decision"] == "approved":
        story.version, story.final_change, story.fix = result["version"], result["change_type"], "none needed"
        return

    data_failing = sorted({c["check"] for c in result["checks"] if not c["passed"]} & DATA_CHECK_NAMES)
    if data_failing:
        refused = api.post(f"/suggestions/{result['suggestion_id']}/approve", {"approved_by": APPROVER})
        if refused.status_code != 409:
            raise RunnerError(f"approving {story.tenant} {story.dataset} as written answered {refused.status_code}")
        story.as_written = f"409 {refused.json()['type'].rsplit('/', 1)[-1]} ({', '.join(data_failing)} still fails)"
    elif fixes:
        story.as_written = "not tried: no data check fails, so it would be accepted; the fix is the person's call"
    approval: dict[str, Any] = {"approved_by": APPROVER, "columns": fixes}
    approved = api.post(f"/suggestions/{result['suggestion_id']}/approve", approval)
    if approved.status_code != 200:
        raise RunnerError(f"approving {story.tenant} {story.dataset}: {approved.status_code} {approved.text}")
    final = approved.json()
    story.version, story.final_change = final["version"], final["change_type"]
    story.fix = describe_fix(fixes) if fixes else "none: a person approves it as written"


def final_version(story: Story) -> str:
    if story.final_change is None:
        return f"version {story.version} again: the design is now identical to it, so no new version is saved"
    return f"version {story.version} ({story.final_change})"


def print_story(story: Story) -> None:
    print(f"\n{story.tenant} / {story.dataset}")
    print(f"  AI decision: {story.decision} (change: {story.change_type}), checked in {story.check_s:.2f} s")
    for line in story.failing:
        print(f"  failing: {line}")
    for line in story.within_bar:
        print(f"  within the 0.1% bar: {line}")
    if story.as_written:
        print(f"  approve as written: {story.as_written}")
    if story.decision != "approved":
        how = f"approve with the fix ({story.fix})" if story.as_written else "a person approves it as written"
        print(f"  {how}: {final_version(story)}")
    if story.why:
        print(f"  why it matters: {story.why}")


# -- the run ----------------------------------------------------------------------------------------------------


@dataclass
class Run:
    stories: list[Story] = field(default_factory=list)
    joins: list[tuple[int, str, str, str, dict[str, Any]]] = field(default_factory=list)
    bonus: list[tuple[str, str, str, str]] = field(default_factory=list)  # step, answer, readers then see, why
    url: str = ""  # the demo database, for what the API doesn't list (jobs, builds)
    evidence: list[str] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)

    @contextmanager
    def timed(self, step: str) -> Iterator[None]:
        started = time.perf_counter()
        try:
            yield
        finally:
            self.timings[step] = time.perf_counter() - started


def term(run: Run, apis: dict[str, Api], number: int, stems: list[str]) -> None:
    folder = ROOT / "suggestions" / f"term_{number}"
    fixes = term1_fixes() if number == 1 else TERM2_FIXES
    print(f"\n=== Term {number}: the AI's {len(stems)} suggestions, exactly as written ===")
    stories = []
    with run.timed(f"term {number}: suggestions and approvals"):
        for stem in stems:
            body = json.loads((folder / f"{stem}.json").read_text(encoding="utf-8"))
            story = Story(number, body["tenant_id"], body["dataset"])
            suggest_and_settle(apis[story.tenant], story, body, fixes.get((story.tenant, story.dataset), []))
            print_story(story)
            stories.append(story)
    print(f"\n=== Term {number}: building every resulting version ===")
    with run.timed(f"term {number}: builds"):
        for story in stories:
            if story.version is None:
                raise RunnerError(f"{story.tenant} {story.dataset} has no version to build")
            if (number, story.tenant, story.dataset) == ACTIVATED_IN_TERM_2:
                activate_term_2(run, apis[story.tenant], story)
                continue
            job, story.build_s = apis[story.tenant].build(story.dataset, story.version)
            story.build = f"{job['rows_received']:,} / {job['rows_loaded']:,} / {job['rows_rejected']:,}"
            print(
                f"  {story.tenant} / {story.dataset} v{story.version}: {job['rows_received']:,} received = "
                f"{job['rows_loaded']:,} loaded + {job['rows_rejected']:,} rejected ({story.build_s:.2f} s)"
            )
            if (number, story.tenant, story.dataset) == ACTIVATED_IN_TERM_1:
                activate_term_1(run, apis[story.tenant], story)
    print(f"\n=== Term {number}: join checks ===")
    with run.timed(f"term {number}: joins"):
        for tenant, left, right in JOINS:
            body = {
                "left": {"dataset": left, "column": "student_id"},
                "right": {"dataset": right, "column": "student_id"},
            }
            response = apis[tenant].post("/joins/check", body)
            if response.status_code != 200:
                raise RunnerError(f"join check {tenant} {left} -> {right}: {response.status_code} {response.text}")
            result = response.json()
            run.joins.append((number, tenant, left, right, result))
            print(
                f"  {tenant}: {left} -> {right} on student_id: {result['kind']}, match_rate {result['match_rate']:.3f}"
                f", double_counts {str(result['double_counts']).lower()}: {result['decision'].upper()}"
            )
            print(f"    why it matters: {JOIN_WHY[tenant]}")
    run.stories += stories


# -- bonus: activate and roll back ------------------------------------------------------------------------------

BONUS_TENANT: Final = "green_valley"
ACTIVATED_IN_TERM_1: Final = (1, BONUS_TENANT, "exam_marks")
ACTIVATED_IN_TERM_2: Final = (2, BONUS_TENANT, "exam_marks")


def build_record(url: str, dataset: str, version: int) -> tuple[int, str]:
    """How many build jobs a version has had, and its live build as received / loaded / rejected (read from the demo
    database: the API has no list of jobs)."""
    key = (BONUS_TENANT, dataset, version)
    with psycopg.connect(url) as conn:
        jobs = conn.execute(
            "SELECT count(*) FROM jobs j JOIN datasets d USING (dataset_id)"
            " WHERE d.tenant_id = %s AND d.name = %s AND j.version = %s",
            key,
        ).fetchone()
        live = conn.execute(
            "SELECT rows_received, rows_loaded, rows_rejected FROM clean_tables c JOIN datasets d USING (dataset_id)"
            " WHERE d.tenant_id = %s AND d.name = %s AND c.version = %s",
            key,
        ).fetchone()
    counts = f"{live[0]:,} / {live[1]:,} / {live[2]:,}" if live else "not built"
    return (int(jobs[0]) if jobs else 0), counts


def version_of(run: Run, term_number: int, dataset: str) -> int:
    for story in run.stories:
        if (story.term, story.tenant, story.dataset) == (term_number, BONUS_TENANT, dataset) and story.version:
            return story.version
    raise RunnerError(f"no term {term_number} version of {BONUS_TENANT} {dataset}")


def say(run: Run, step: str, answer: str, readers: int, why: str) -> None:
    run.bonus.append((step, answer, f"v{readers}", why))
    print(f"  {step}: {answer}; readers now see v{readers}")
    print(f"    {why}")


def exact_sum(rows: dict[tuple[str, int], dict[str, Any]], keys: set[tuple[str, int]], meaning: str) -> Decimal:
    return sum((Decimal(str(rows[k][meaning])) for k in keys if rows[k][meaning] is not None), Decimal(0))


def activate_term_1(run: Run, gv: Api, story: Story) -> None:
    """Term 1's exam_marks version, just built, is activated: the first activation, so nothing is compared."""
    if story.version is None:
        raise RunnerError(f"{BONUS_TENANT} {story.dataset} has no term 1 version")
    body, seconds = gv.act(story.dataset, story.version, "activate", 200)
    print(f"  {BONUS_TENANT} / {story.dataset} v{story.version}: activated ({seconds:.2f} s)")
    run.bonus.append(
        (
            f"term 1: activate v{story.version} (just built)",
            f"200, active_version {body['active_version']} in {seconds:.1f} s",
            f"v{gv.readers_see(story.dataset)}",
            "The first activation: nothing was active, so nothing is compared (the contract's rule; api-notes "
            f"section 15). Readers already saw v{story.version}, the only build; now it is the active version.",
        )
    )


def activate_term_2(run: Run, gv: Api, story: Story) -> None:
    """Term 2's exam_marks version goes live by activation instead of a build: activate builds v2, compares it with
    the active v1 and switches (the flow a client runs at the start of a term)."""
    dataset, v2 = story.dataset, story.version
    v1 = version_of(run, 1, dataset)
    if v2 is None:
        raise RunnerError(f"{BONUS_TENANT} {dataset} has no term 2 version")
    before = gv.readers_see(dataset)
    body, story.build_s = gv.act(dataset, v2, "activate", 200)
    _, counts = build_record(run.url, dataset, v2)
    story.build = f"{counts} (built by activate)"
    print(
        f"  {BONUS_TENANT} / {dataset} v{v2}: activated instead of built (v{before} was active): {counts} "
        f"received / loaded / rejected ({story.build_s:.2f} s)"
    )
    old, new = gv.rows(dataset, v1), gv.rows(dataset, v2)
    both = old.keys() & new.keys()
    sums = ", ".join(
        f"{meaning} {exact_sum(old, both, meaning):,} in v{v1} and {exact_sum(new, both, meaning):,} in v{v2}"
        for meaning in ("marks", "max_marks")
    )
    run.bonus.append(
        (
            f"term 2: activate v{v2} (Marks integer -> decimal, type_widened; approved, not built)",
            f"200, active_version {body['active_version']} in {story.build_s:.1f} s",
            f"v{gv.readers_see(dataset)}",
            f"v{v2} was built on the way ({counts} received / loaded / rejected) and compared with the active "
            f"v{before} (term 1's build). No row v{v1} loads is lost ({len(old.keys() - new.keys())} rejected by "
            f"v{v2}). Over the {len(both):,} rows both load: {sums}. The {len(new.keys() - old.keys()):,} term 2 "
            f"rows only v{v2} loads are not compared.",
        )
    )


def bonus_exam_marks(run: Run, gv: Api) -> None:
    dataset = "exam_marks"
    v1, v2 = version_of(run, 1, dataset), version_of(run, 2, dataset)
    print(f"\n{BONUS_TENANT} / {dataset}: v{v1} was activated in term 1, v{v2} over it in term 2")
    for step, answer, readers, why in run.bonus:
        print(f"  {step}: {answer}; readers then saw {readers}\n    {why}")

    swapped = json.loads((ROOT / "suggestions" / "term_2" / "green_valley_exam_marks.json").read_text("utf-8"))
    flip = {"marks": "max_marks", "max_marks": "marks"}
    for column in swapped["columns"]:
        column["meaning"] = flip.get(column["meaning"], column["meaning"])
    result, v3 = gv.approved_version(swapped)
    problem, _ = gv.act(dataset, v3, "activate", 409)
    code = problem["type"].rsplit("/", 1)[-1]
    totals = "; ".join(f"{t['column']} {t['active_sum']} -> {t['new_sum']}" for t in problem["totals"])
    say(
        run,
        f"activate v{v3} (Marks and Max_Marks meanings swapped; {result['decision']}, change "
        f"{result['change_type']}, approved by a person)",
        f"409 {code}",
        gv.readers_see(dataset),
        f"Over the {problem['rows_compared']:,} rows both load the sums change: {totals}.",
    )
    run.evidence.append(f"**activate v{v3} of {dataset}, refused ({code}).** Detail: {problem['detail']}")
    for t in problem["totals"]:
        students = ", ".join(f"{s['student_id']} {s['active_total']} -> {s['new_total']}" for s in t["students"][:3])
        line = (
            f"{t['column']}: {t['active_sum']} -> {t['new_sum']}; {t['students_changed']:,} students' totals "
            f"change, e.g. {students}"
        )
        run.evidence.append(f"- {line}")
        print(f"      {line}")

    body, _ = gv.act(dataset, v2, "rollback", 200)
    say(
        run,
        f"roll back v{v2}",
        f"200, active_version {body['active_version']}",
        gv.readers_see(dataset),
        f"Readers return to v{v1}, the version active before v{v2}, with no comparison: it was accepted before. "
        f"v{v2} stays built and is the highest version, but v{v1} is active, so readers don't drift to v{v2}.",
    )
    problem, _ = gv.act(dataset, v1, "rollback", 409)
    say(
        run, f"roll back v{v1}", f"409 {problem['type'].rsplit('/', 1)[-1]}", gv.readers_see(dataset), problem["detail"]
    )


def bonus_attendance(run: Run, gv: Api, url: str) -> None:
    dataset = "attendance"
    dated = version_of(run, 1, dataset)
    design = json.loads((ROOT / "suggestions" / "term_1" / "green_valley_attendance.json").read_text("utf-8"))
    for column in design["columns"]:
        if column["source_name"] == "Date":
            column["type"] = "text"
            column.pop("format", None)
    result, text = gv.approved_version(design)
    print(
        f"\n{BONUS_TENANT} / {dataset}: Date as text is v{text} ({result['decision']}, change "
        f"{result['change_type']}, approved by a person)"
    )

    before = gv.readers_see(dataset)
    _, dated_counts = build_record(url, dataset, dated)
    body, seconds = gv.act(dataset, text, "activate", 200)
    _, counts = build_record(url, dataset, text)
    say(
        run,
        f"activate v{text} (Date as text)",
        f"200, active_version {body['active_version']} in {seconds:.1f} s",
        gv.readers_see(dataset),
        f"The first activation of {dataset}: nothing was active, so nothing is compared (readers saw v{before} by "
        f"default, Date as a date: {dated_counts}). v{text} was built on the way ({counts} received / loaded / "
        "rejected); as text, every Date loads.",
    )

    problem, _ = gv.act(dataset, dated, "activate", 409)
    code = problem["type"].rsplit("/", 1)[-1]
    say(
        run,
        f"activate v{dated} (Date as a date, DD/MM/YYYY; build {dated_counts})",
        f"409 {code}",
        gv.readers_see(dataset),
        f"Compared with the active v{text}: v{dated} would drop {problem['rows_lost']:,} rows v{text} loads; the "
        f"problem lists {len(problem['rows'])} of them.",
    )
    run.evidence.append(f"**activate v{dated} of {dataset}, refused ({code}).** Detail: {problem['detail']}")
    for row in problem["rows"]:
        line = f"{row['source_file']} row {row['source_row']}: {row['column']} {row['reason']}"
        run.evidence.append(f"- {line}")
        print(f"      {line}")


def bonus(run: Run, gv: Api, url: str) -> None:
    print("\n=== Bonus: activate and roll back without downtime ===")
    with run.timed("bonus: activate and roll back"):
        bonus_exam_marks(run, gv)
        bonus_attendance(run, gv, url)


# -- docs/demo-output.md ----------------------------------------------------------------------------------------


def cell(text: str) -> str:
    return text.replace("|", "\\|") or "-"


def term_table(stories: list[Story]) -> list[str]:
    lines = [
        "| Tenant | Dataset | AI decision (change) | Failing checks | Fix | Final version (change) | "
        "Build: received / loaded / rejected |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for s in stories:
        checks = "; ".join(s.failing + [f"{line} (within the 0.1% bar)" for line in s.within_bar])
        if s.as_written:
            checks += f". Approve as written: {s.as_written}"
        lines.append(
            f"| {s.tenant} | {s.dataset} | {s.decision} ({s.change_type}) | {cell(checks)} | {cell(s.fix)} | "
            f"{final_version(s)} | {s.build} |"
        )
    lines.append("")
    lines += [f"- **{s.tenant} / {s.dataset}.** {s.why}" for s in stories if s.why]
    return lines


def write_report(run: Run, path: Path) -> None:
    out = [
        "# `make demo`: every trap in the seed, caught",
        "",
        f"Generated by `make demo` (scripts/demo_suggestions.py) on {datetime.now(UTC):%Y-%m-%d %H:%M} UTC, on",
        f"a throwaway database ({DEMO_DATABASE}) that it creates, seeds and drops. Every suggestion is sent exactly as",
        "the AI wrote it. A suggestion that needs a person is first approved as written (refused with a 409 when a",
        "data check fails), then approved with the fix: the public kit's `TERM1_FIXES` in term 1, Att_Date back in",
        "the ID for Sunrise attendance in term 2.",
    ]
    for number in (1, 2):
        stories = [s for s in run.stories if s.term == number]
        out += ["", f"## Term {number}", "", *term_table(stories)]
    out += [
        "",
        "## Join checks (on student_id, default versions)",
        "",
        "| Term | Tenant | Left -> right | Left rows | Right rows | Left unique | Right unique | Match rate | Kind | "
        "Double counts | Decision |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for number, tenant, left, right, r in run.joins:
        out.append(
            f"| {number} | {tenant} | {left} -> {right} | {r['left_rows']:,} | {r['right_rows']:,} | "
            f"{str(r['left_unique']).lower()} | {str(r['right_unique']).lower()} | {r['match_rate']:.3f} | "
            f"{r['kind']} | {str(r['double_counts']).lower()} | **{r['decision']}** |"
        )
    out += ["", *[f"- **{tenant}.** {why}" for tenant, why in JOIN_WHY.items()]]
    out += [
        "",
        f"## Bonus: activate and roll back ({BONUS_TENANT})",
        "",
        "Readers that name no version read the active one (the highest built one while nothing is active). A new",
        "version is compared with the active one; the first activation has nothing to compare. The build runs",
        "before the switch, outside the dataset lock; the switch is one short transaction.",
        "",
        "| Step | Answer | Readers then see | Why |",
        "| --- | --- | --- | --- |",
        *[f"| {cell(step)} | {cell(answer)} | {readers} | {cell(why)} |" for step, answer, readers, why in run.bonus],
        "",
        "The evidence each refusal carries in its problem body:",
    ]
    for line in run.evidence:
        out += [line] if line.startswith("- ") else ["", line, ""]
    out += ["", "## Timings", "", "| Step | Seconds |", "| --- | --- |"]
    out += [f"| {step} | {seconds:.1f} |" for step, seconds in run.timings.items()]
    slowest = max(run.stories, key=lambda s: s.build_s)
    out += [
        "",
        f"The slowest build was {slowest.tenant} / {slowest.dataset} ({slowest.build:} rows) in "
        f"{slowest.build_s:.2f} s as the client saw it, polling included.",
        "",
    ]
    path.write_text("\n".join(out), encoding="utf-8")


# -- main -------------------------------------------------------------------------------------------------------


def _exit_on_sigterm(signum: int, _frame: object) -> NoReturn:
    raise SystemExit(128 + signum)  # so the finally blocks stop the server and drop the database


def main() -> int:
    env = environment_with_dotenv(os.environ)
    signal.signal(signal.SIGTERM, _exit_on_sigterm)
    main_url = env.get("DATABASE_URL")
    if not main_url:
        print(
            "demo: set DATABASE_URL (see .env.example); the demo uses its server, never its database", file=sys.stderr
        )
        return 1
    keys = json.loads((ROOT / "seed" / "tenants.json").read_text(encoding="utf-8"))
    run = Run()
    started = time.perf_counter()
    try:
        with throwaway_database(main_url) as demo_url:
            run.url = demo_url
            print(f"Created {DEMO_DATABASE}; migrating it and loading the term 1 seed", flush=True)
            with run.timed("setup: migrate and load term 1"):
                testdb.migrate(demo_url)
                testdb.load_seed(demo_url, term=1)
            with temporary_server(demo_url, env) as base_url:
                apis = {tenant: Api(base_url, tenant, key) for key, tenant in keys.items()}
                term(run, apis, 1, TERM1)
                print("\nLoading the term 2 seed", flush=True)
                with run.timed("setup: load term 2"):
                    testdb.load_seed(demo_url, term=2)
                term(run, apis, 2, TERM2)
                bonus(run, apis[BONUS_TENANT], demo_url)
        run.timings["total, including creating and dropping the database"] = time.perf_counter() - started
    except (RunnerError, httpx.HTTPError, psycopg.Error) as error:
        print(f"demo: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("demo: interrupted; the server was stopped and the demo database dropped", file=sys.stderr)
        return 130
    write_report(run, OUTPUT)
    print(
        f"\nDropped {DEMO_DATABASE}. Wrote {OUTPUT.relative_to(ROOT)}; "
        f"the run took {time.perf_counter() - started:.1f} s."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
