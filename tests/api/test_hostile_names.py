"""Hostile input through the whole pipeline: a hostile name or value must never harm the database (E3).

Names a school might really send, and names an attacker would: SQL, placeholders and format strings, whitespace and
Unicode, the longest name the contract allows, our own internal column names, and near-duplicates. Each goes in as a
key of raw rows (inserted the way the public kit's make_dataset does) and through every step a client can take:
suggest, approve, build, rows, rejected, failures, versions, and a join of the dataset with itself. Every name must
come back byte for byte wherever the API names a source column; /rows must name its fields by meaning only; the counts
must add up; nothing may answer 500.

Then hostile values (strings, and JSON that isn't a string), hostile dataset names on every route that takes one,
hostile cursors, ids and keys. The last test compares the catalog and raw_records with a snapshot taken before the
first: nothing outside this module's own datasets may have changed.

Elsewhere: tests/unit/test_sql_safety.py proves statically that no SQL is built from strings, and tests/db/test_build.py
takes one hostile name through the services. This module is the whole HTTP surface.
"""

from __future__ import annotations

import base64
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.domain.design import Meaning
from tests.api.conftest import GV, PROBLEM, Row, add_rows, check, col, key_headers, problem, wait_for_job
from tests.routes import tenant_routes

PREFIX = "hostile_"
"""Every dataset this module makes starts with it, so the snapshot can leave them out."""

SQL_NAMES = ["marks; DROP TABLE raw_records; --", "'", '"', "''", "\\", "--", "/*", "*/", ";"]
PLACEHOLDER_NAMES = ["%s", "%(x)s", "{}", "{0}", "$1", "?", ":name"]
TEXT_NAMES = ["\n", "a\nb", "\t", "nb\u00a0sp", "zw\u200dj", "📚", "مدرسة", "e\u0301"]
"""A newline (alone and inside a name), a tab, NBSP, a zero-width joiner, an emoji, right-to-left text, and a
combining accent (e + U+0301, which must not be normalised to é)."""
LONGEST = ("longest_" * 25)[:200]
OWN_NAMES = ["source_row", "source_file", "raw_id", "row_data", "tenant_id"]
NEAR_DUPLICATES = ["Marks", "Marks ", "marks"]

NAME_GROUPS = {
    "sql": SQL_NAMES,
    "placeholders": PLACEHOLDER_NAMES,
    "text": [*TEXT_NAMES, LONGEST],
    "own": OWN_NAMES + NEAR_DUPLICATES,
}
MEANINGS = [meaning.value for meaning in Meaning if meaning is not Meaning.STUDENT_ID]
ROWS = 1000
TRIM = " \t\n\r\f\v"


def no_500(response: Any) -> Any:
    assert response.status_code < 500, response.text
    if response.status_code >= 400:
        assert response.headers["content-type"] == PROBLEM
    return response


def get(client: TestClient, path: str, **params: Any) -> Any:
    return no_500(client.get(f"/v1/tenants/{GV}{path}", params=params, headers=key_headers(GV)))


def post(client: TestClient, path: str, body: object) -> Any:
    return no_500(client.post(f"/v1/tenants/{GV}{path}", json=body, headers=key_headers(GV)))


def built(client: TestClient, dataset: str, version: int) -> dict[str, Any]:
    response = post(client, f"/datasets/{dataset}/builds", {"version": version})
    assert response.status_code == 202, response.text
    job = wait_for_job(client, response.json()["job_id"])
    assert job["status"] == "succeeded", job
    return job


def every_row(client: TestClient, dataset: str, version: int) -> list[dict[str, Any]]:
    """Every row of a built version, page by page through the cursors."""
    found: list[dict[str, Any]] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"version": version, "limit": 1000} | ({"cursor": cursor} if cursor else {})
        page = get(client, f"/datasets/{dataset}/rows", **params).json()
        found += page["rows"]
        cursor = page["next_cursor"]
        if cursor is None:
            return found


def self_join(client: TestClient, dataset: str) -> dict[str, Any]:
    side = {"dataset": dataset, "column": "student_id"}
    response = post(client, "/joins/check", {"left": side, "right": side})
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()
    return result


# -- the snapshot -----------------------------------------------------------------------------------------------

CATALOG = """
SELECT 'schema', n.nspname, n.nspname, pg_get_userbyid(n.nspowner)
FROM pg_namespace n WHERE n.nspname IN ('public', 'clean')
UNION ALL
SELECT 'relation ' || c.relkind::text, n.nspname, c.relname, pg_get_userbyid(c.relowner)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname IN ('public', 'clean')
UNION ALL
SELECT 'function', n.nspname, p.oid::regprocedure::text, pg_get_userbyid(p.proowner)
FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname IN ('public', 'clean')
UNION ALL
SELECT 'trigger', n.nspname, pg_get_triggerdef(t.oid), pg_get_userbyid(c.relowner)
FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE NOT t.tgisinternal AND n.nspname IN ('public', 'clean')
"""
RAW_RECORDS = """
SELECT count(*), max(id), md5(string_agg(
    concat_ws('|', id, tenant_id, dataset, source_file, source_row, row_data::text), E'\\n' ORDER BY id))
FROM raw_records WHERE dataset NOT LIKE %s
"""


@dataclass(frozen=True)
class Snapshot:
    catalog: frozenset[tuple[str, str, str, str]]
    raw_records: tuple[Any, ...]


def snapshot(url: str) -> Snapshot:
    """The catalog of schemas public and clean (with owners) and raw_records, minus this module's own datasets and
    their clean tables (named d{dataset_id}_...)."""
    with psycopg.connect(url, autocommit=True) as conn:
        ours = [
            f"d{row[0]}_"
            for row in conn.execute("SELECT dataset_id FROM datasets WHERE name LIKE %s", (PREFIX + "%",)).fetchall()
        ]
        catalog = frozenset(
            row
            for row in conn.execute(CATALOG).fetchall()
            if not (row[1] == "clean" and any(row[2].startswith(prefix) for prefix in ours))
        )
        raw = conn.execute(RAW_RECORDS, (PREFIX.replace("_", "\\_") + "%",)).fetchone()
    assert raw is not None
    return Snapshot(catalog, tuple(raw))


@pytest.fixture(scope="module")
def before(api_db: str) -> Snapshot:
    """Taken before any test here touches the database: every fixture that does depends on this one."""
    return snapshot(api_db)


# -- hostile names, through the pipeline ------------------------------------------------------------------------


def leading_zero_row(position: int) -> int:
    return ROWS // 2 + position


def name_rows(names: list[str]) -> list[Row]:
    """1,000 rows. The column of names[j] holds "bad" in row j + 1 (cannot_convert, so the build rejects that row),
    a leading zero in row 500 + j (a judgement check a person accepts), and the row number everywhere else."""
    rows: list[Row] = []
    for number in range(1, ROWS + 1):
        values: dict[str, str | None] = {"ID": f"S{number:04d}"}
        for position, name in enumerate(names):
            if number == position + 1:
                values[name] = "bad"
            elif number == leading_zero_row(position):
                values[name] = f"0{number}"
            else:
                values[name] = str(number)
        rows.append(("hostile.csv", number, values))
    return rows


@dataclass(frozen=True)
class Pipeline:
    dataset: str
    names: list[str]
    meanings: dict[str, str]
    suggested: dict[str, Any]
    approved: dict[str, Any]
    job: dict[str, Any]
    rows: list[dict[str, Any]]
    rejected: list[dict[str, Any]]
    failures: dict[str, list[dict[str, Any]]]
    versions: dict[str, Any]
    detail: dict[str, Any]
    join: dict[str, Any]


def run_pipeline(client: TestClient, url: str, group: str, names: list[str]) -> Pipeline:
    dataset = f"{PREFIX}{group}_{uuid.uuid4().hex[:8]}"
    add_rows(url, GV, dataset, name_rows(names))
    meanings = dict(zip(names, MEANINGS, strict=False))
    columns = [col("ID", "student_id", pid=True)] + [col(name, meanings[name], "integer") for name in names]

    suggested = post(client, "/suggestions", {"dataset": dataset, "columns": columns})
    assert suggested.status_code == 201, suggested.text
    sid = suggested.json()["suggestion_id"]
    approved = post(client, f"/suggestions/{sid}/approve", {"approved_by": "tests"})
    assert approved.status_code == 200, approved.text
    version = approved.json()["version"]
    job = built(client, dataset, version)
    return Pipeline(
        dataset=dataset,
        names=names,
        meanings=meanings,
        suggested=suggested.json(),
        approved=approved.json(),
        job=job,
        rows=every_row(client, dataset, version),
        rejected=get(client, f"/datasets/{dataset}/rejected", version=version, limit=1000).json()["items"],
        failures={
            name: get(client, f"/suggestions/{sid}/failures", column=name, limit=1000).json()["items"] for name in names
        },
        versions=get(client, f"/datasets/{dataset}/versions").json(),
        detail=get(client, f"/datasets/{dataset}/versions/{version}").json(),
        join=self_join(client, dataset),
    )


@pytest.fixture(scope="module")
def through(client: TestClient, api_db: str, before: Snapshot) -> dict[str, Pipeline]:
    return {group: run_pipeline(client, api_db, group, names) for group, names in NAME_GROUPS.items()}


GROUPS = pytest.mark.parametrize("group", list(NAME_GROUPS))


@GROUPS
def test_every_name_comes_back_byte_for_byte(through: dict[str, Pipeline], group: str) -> None:
    run = through[group]

    for position, name in enumerate(run.names):
        assert check(run.suggested, "column_exists", name)["passed"]
        type_cast = check(run.suggested, "type_cast", name)
        assert (type_cast["checked"], type_cast["failed"], type_cast["passed"]) == (ROWS, 1, True)
        assert [(s["source_row"]) for s in type_cast["sample_rows"]] == [position + 1]
        assert check(run.suggested, "leading_zeros", name)["failed"] == 1
        assert [(f["check"], f["column"], f["value"]) for f in run.failures[name]] == [
            ("type_cast", name, "bad"),
            ("leading_zeros", name, f"0{leading_zero_row(position)}"),
        ]
    assert {c["column"] for c in run.suggested["checks"]} == {*run.names, "ID", None}
    assert [(item["column"], item["value"], item["reason"]) for item in run.rejected] == [
        (name, "bad", "cannot_convert") for name in run.names
    ]
    assert [c["source_name"] for c in run.detail["columns"]] == ["ID", *run.names]
    assert [c["meaning"] for c in run.detail["columns"]] == ["student_id", *(run.meanings[n] for n in run.names)]
    assert [v["version"] for v in run.versions["versions"]] == [1]


@GROUPS
def test_rows_are_named_by_meaning_only(through: dict[str, Pipeline], group: str) -> None:
    run = through[group]
    fields = {"source_file", "source_row", "student_id", *run.meanings.values()}

    assert [row["source_row"] for row in run.rows] == list(range(len(run.names) + 1, ROWS + 1))
    for row in run.rows:
        assert set(row) == fields
        number = row["source_row"]
        assert row["student_id"] == f"S{number:04d}"
        assert all(row[meaning] == number for meaning in run.meanings.values())


@GROUPS
def test_the_counts_add_up(through: dict[str, Pipeline], group: str) -> None:
    run = through[group]
    rejected = len(run.names)

    assert (run.job["rows_received"], run.job["rows_loaded"], run.job["rows_rejected"]) == (
        ROWS,
        ROWS - rejected,
        rejected,
    )
    assert len(run.rows) == ROWS - rejected
    assert len(run.rejected) == rejected
    assert sum(check(run.suggested, "type_cast", name)["failed"] for name in run.names) == rejected
    assert (run.suggested["decision"], run.approved["decision"], run.approved["version"]) == (
        "needs_review",
        "approved",
        1,
    )
    assert run.join == {
        "left_rows": ROWS - rejected,
        "right_rows": ROWS - rejected,
        "left_unique": True,
        "right_unique": True,
        "match_rate": 1.0,
        "kind": "one_to_one",
        "double_counts": False,
        "decision": "safe",
    }


def test_near_duplicate_names_stay_three_columns(through: dict[str, Pipeline]) -> None:
    run = through["own"]
    meanings = [run.meanings[name] for name in NEAR_DUPLICATES]

    assert len(set(meanings)) == 3
    assert [c["source_name"] for c in run.detail["columns"] if c["source_name"].lower().strip() == "marks"] == [
        "Marks",
        "Marks ",
        "marks",
    ]


def test_a_name_with_a_newline_stays_inside_one_json_log_line(
    client: TestClient, logs: Callable[[], list[dict[str, Any]]], through: dict[str, Pipeline]
) -> None:
    run = through["text"]
    columns = [col("ID", "student_id", pid=True)] + [col(n, run.meanings[n], "integer") for n in run.names]

    assert post(client, "/suggestions", {"dataset": run.dataset, "columns": columns}).status_code == 201

    lines = [line for line in logs() if line["message"] == "suggestion checked"]  # logs() parses each line as JSON
    assert len(lines) == 1
    assert any(reason.startswith("leading_zeros on a\nb:") for reason in lines[0]["review_reasons"])


def test_200_characters_is_the_longest_name(client: TestClient, through: dict[str, Pipeline]) -> None:
    run = through["text"]
    assert LONGEST in run.names
    assert len(LONGEST) == 200

    response = post(client, "/suggestions", {"dataset": run.dataset, "columns": [col(LONGEST + "x", "student_id")]})
    body = problem(response, 422, "invalid_suggestion")
    assert [error["path"] for error in body["errors"]] == ["body.columns.0.source_name"]


# -- hostile values ---------------------------------------------------------------------------------------------

VALUE_STRINGS = SQL_NAMES + PLACEHOLDER_NAMES + TEXT_NAMES
EMPTY_VALUES = ["'; DROP TABLE raw_records; --", "%s"]
JSON_AS_TEXT: list[tuple[object, str | None]] = [
    (5, "5"),
    (3.5, "3.5"),
    (True, "true"),
    (False, "false"),
    (None, None),
    ({"a": 1}, '{"a": 1}'),
    ([1, 2], "[1, 2]"),
]
"""JSON that isn't a string, and what `row_data ->> key` makes of it: the text both the checks and the build read."""
REMARKS: list[object] = [*VALUE_STRINGS, *(value for value, _ in JSON_AS_TEXT), *EMPTY_VALUES, "  %s  ", "kept"]
ID_VALUES = [value for value in VALUE_STRINGS if value and value.strip(TRIM) == value]
VALUE_ROWS = 5000
MARKS: dict[int, tuple[object, int | None, str | None]] = {
    11: (7, 7, None),
    12: (7.5, None, "7.5"),
    13: (True, None, "true"),
    14: ({"a": 1}, None, '{"a": 1}'),
    15: ([1], None, "[1]"),
    16: (None, None, None),
    17: ("", None, None),
    18: (" 42 ", 42, None),
}
"""Row: (raw JSON value, the integer it loads as, the text a cannot_convert reports)."""
PRESENT: dict[int, tuple[object, bool | None, str | None]] = {
    21: (True, True, None),
    22: (False, False, None),
    23: (1, True, None),
    24: (0, False, None),
    25: ({"x": 1}, None, '{"x": 1}'),
    26: ("TRUE", True, None),
}


def remark(number: int) -> tuple[bool, object]:
    """(whether the row has the key, its raw value)."""
    return number % 97 != 0, REMARKS[(number - 1) % len(REMARKS)]


def expected_remark(number: int) -> str | None:
    present, raw = remark(number)
    if not present:
        return None
    text = (
        next((t for v, t in JSON_AS_TEXT if type(v) is type(raw) and v == raw), None)
        if not isinstance(raw, str)
        else raw
    )
    if text is None:
        return None
    trimmed = text.strip(TRIM)
    return None if trimmed == "" or trimmed in EMPTY_VALUES else trimmed


def student_id(number: int) -> str:
    return ID_VALUES[number - 1] if number <= len(ID_VALUES) else f"S{number:05d}"


def value_rows() -> list[Row]:
    rows: list[Row] = []
    for number in range(1, VALUE_ROWS + 1):
        values: dict[str, Any] = {"ID": student_id(number)}
        present, raw = remark(number)
        if present:
            values["Remarks"] = raw
        values["Marks"] = MARKS[number][0] if number in MARKS else str(number % 90 + 10)
        values["Present"] = PRESENT[number][0] if number in PRESENT else ("yes" if number % 2 else "no")
        rows.append(("values.csv", number, values))
    return rows


@dataclass(frozen=True)
class Values:
    dataset: str
    body: dict[str, Any]
    suggested: dict[str, Any]
    job: dict[str, Any]
    rows: list[dict[str, Any]]
    rejected: list[dict[str, Any]]
    failures: list[dict[str, Any]]
    join: dict[str, Any]


@pytest.fixture(scope="module")
def values(client: TestClient, api_db: str, before: Snapshot) -> Values:
    dataset = f"{PREFIX}values_{uuid.uuid4().hex[:8]}"
    add_rows(api_db, GV, dataset, value_rows())
    columns = [
        col("ID", "student_id", pid=True),
        col("Remarks", "remarks", empty=True, empty_values=EMPTY_VALUES),
        col("Marks", "marks", "integer", empty=True),
        col("Present", "attendance_status", "boolean", empty=True),
    ]
    body = {"dataset": dataset, "columns": columns}
    suggested = post(client, "/suggestions", body)
    assert suggested.status_code == 201, suggested.text
    result = suggested.json()
    assert result["decision"] == "approved", result
    sid, version = result["suggestion_id"], result["version"]
    return Values(
        dataset=dataset,
        body=body,
        suggested=result,
        job=built(client, dataset, version),
        rows=every_row(client, dataset, version),
        rejected=get(client, f"/datasets/{dataset}/rejected", version=version, limit=1000).json()["items"],
        failures=get(client, f"/suggestions/{sid}/failures", check="type_cast", limit=1000).json()["items"],
        join=self_join(client, dataset),
    )


def test_checks_and_build_read_values_alike(values: Values) -> None:
    """Both read `row_data ->> key`, so a JSON number, boolean, object or array is the same text to each."""
    rejected = [(r["source_row"], r["column"], r["value"], r["reason"]) for r in values.rejected]
    expected = sorted(
        [(n, "Marks", text, "cannot_convert") for n, (_, _, text) in MARKS.items() if text is not None]
        + [(n, "Present", text, "cannot_convert") for n, (_, _, text) in PRESENT.items() if text is not None]
    )

    assert rejected == expected
    assert [(f["source_row"], f["column"], f["value"], "cannot_convert") for f in values.failures] == expected
    for column in ("Marks", "Present"):
        failed = check(values.suggested, "type_cast", column)["failed"]
        assert failed == sum(1 for item in expected if item[1] == column)
    assert (values.job["rows_received"], values.job["rows_loaded"], values.job["rows_rejected"]) == (
        VALUE_ROWS,
        VALUE_ROWS - len(expected),
        len(expected),
    )


def test_hostile_values_load_as_values(values: Values) -> None:
    rejected = {n for n, (_, _, text) in (MARKS | PRESENT).items() if text is not None}
    loaded = [n for n in range(1, VALUE_ROWS + 1) if n not in rejected]

    assert [row["source_row"] for row in values.rows] == loaded
    for row in values.rows:
        number = row["source_row"]
        assert row["student_id"] == student_id(number)
        assert row["remarks"] == expected_remark(number), number
        assert row["marks"] == (MARKS[number][1] if number in MARKS else number % 90 + 10)
        assert row["attendance_status"] == (PRESENT[number][1] if number in PRESENT else bool(number % 2))
    assert values.join["kind"] == "one_to_one"
    assert (values.join["left_rows"], values.join["match_rate"], values.join["decision"]) == (len(loaded), 1.0, "safe")


def test_empty_values_are_compared_as_values(values: Values) -> None:
    """empty_values holding SQL and %s: rows holding exactly those (after trimming) load as null, nothing else does."""
    by_row = {row["source_row"]: row["remarks"] for row in values.rows}
    emptied = [
        n
        for n in by_row
        if remark(n)[0] and isinstance(remark(n)[1], str) and str(remark(n)[1]).strip(TRIM) in EMPTY_VALUES
    ]

    assert emptied
    assert all(by_row[n] is None for n in emptied)
    assert {by_row[n] for n in by_row if remark(n)[1] == "kept" and remark(n)[0]} == {"kept"}


# -- hostile dataset names, cursors, ids and keys ---------------------------------------------------------------

HOSTILE_DATASETS = ["x'; drop table raw_records; --", "..", "%2e%2e", "Students", "a" * 64, ""]


def dataset_routes() -> list[tuple[str, str]]:
    """Every route with {dataset} in its path, found from the routers, so a new one is covered."""
    return sorted(
        (method, route.path) for route in tenant_routes() if "{dataset}" in route.path for method in route.methods or ()
    )


@pytest.mark.parametrize("name", HOSTILE_DATASETS)
@pytest.mark.parametrize(("method", "template"), dataset_routes())
def test_a_hostile_dataset_name_in_a_path_is_404(
    client: TestClient, before: Snapshot, method: str, template: str, name: str
) -> None:
    path = template.replace("{tenant}", GV).replace("{dataset}", quote(name, safe="%")).replace("{version}", "1")
    response = client.request(method, path, params={"version": 1}, json={"version": 1}, headers=key_headers(GV))
    problem(no_500(response), 404, "not_found")


@pytest.mark.parametrize("name", HOSTILE_DATASETS)
def test_a_hostile_dataset_name_in_a_body(client: TestClient, before: Snapshot, name: str) -> None:
    """POST /suggestions applies the contract's pattern (422); a join side has no pattern, so it is not found (404)."""
    suggested = post(client, "/suggestions", {"dataset": name, "columns": [col("ID", "student_id")]})
    body = problem(suggested, 422, "invalid_suggestion")
    assert [error["path"] for error in body["errors"]] == ["body.dataset"]

    for side in ("left", "right"):
        other = "right" if side == "left" else "left"
        sides = {
            side: {"dataset": name, "column": "student_id"},
            other: {"dataset": "students", "column": "student_id"},
        }
        body = problem(post(client, "/joins/check", sides), 404, "not_found")
        assert body["detail"].startswith(f"{side}: ")


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


@pytest.fixture(scope="module")
def cursors(client: TestClient, values: Values, through: dict[str, Pipeline]) -> dict[str, str]:
    """Real cursors: of the values dataset, of another dataset with the same version number, and of two suggestions."""
    other = through["sql"]
    again = post(client, "/suggestions", values.body).json()["suggestion_id"]  # the same check run number, 1

    def first(path: str, **params: Any) -> str:
        cursor: str = get(client, path, limit=1, **params).json()["next_cursor"]
        assert cursor
        return cursor

    return {
        "rows": first(f"/datasets/{values.dataset}/rows"),
        "rejected": first(f"/datasets/{values.dataset}/rejected", version=1),
        "failures": first(f"/suggestions/{values.suggested['suggestion_id']}/failures"),
        "other dataset's rows": first(f"/datasets/{other.dataset}/rows"),
        "other dataset's rejected": first(f"/datasets/{other.dataset}/rejected", version=1),
        "other suggestion's failures": first(f"/suggestions/{again}/failures"),
    }


FORGED = {
    "base64 of SQL": b64(b"'; DROP TABLE raw_records; --"),
    "base64 of JSON with wrong types": b64(b'{"k":"rows","v":"1","f":1,"r":"x","i":null}'),
    "base64 of a huge number": b64(b"9" * 5000),
    "base64 of a cursor with a huge raw id": b64(b'{"k":"rows","v":1,"f":"a.csv","r":1,"i":' + b"9" * 40 + b"}"),
    "base64 of a cursor with a huge version": b64(b'{"k":"rows","v":' + b"9" * 40 + b',"f":"a.csv","r":1,"i":1}'),
}
WRONG_REAL = {
    "rows": ["rejected", "failures", "other dataset's rows"],
    "rejected": ["rows", "failures", "other dataset's rejected"],
    "failures": ["rows", "rejected", "other suggestion's failures"],
}


@pytest.mark.parametrize("endpoint", ["rows", "rejected", "failures"])
def test_a_hostile_cursor_is_422(client: TestClient, values: Values, cursors: dict[str, str], endpoint: str) -> None:
    path = {
        "rows": f"/datasets/{values.dataset}/rows",
        "rejected": f"/datasets/{values.dataset}/rejected",
        "failures": f"/suggestions/{values.suggested['suggestion_id']}/failures",
    }[endpoint]
    params = {"version": 1} if endpoint == "rejected" else {}
    assert get(client, path, cursor=cursors[endpoint], **params).status_code == 200  # its own cursor works

    sent = list(FORGED.values()) + [cursors[name] for name in WRONG_REAL[endpoint]]
    for cursor in sent:
        problem(get(client, path, cursor=cursor, **params), 422, "invalid_cursor")


HOSTILE_IDS = ["'; DROP TABLE suggestions; --", "x" * 10_240, "ü🙂\u202e", str(uuid.uuid4()) + "' OR '1'='1"]


@pytest.mark.parametrize("hostile", HOSTILE_IDS, ids=["sql", "10 KB", "unicode", "uuid then sql"])
def test_a_hostile_id_is_404(client: TestClient, before: Snapshot, hostile: str) -> None:
    quoted = quote(hostile, safe="")
    for method, path, body in [
        ("GET", f"/suggestions/{quoted}", None),
        ("POST", f"/suggestions/{quoted}/approve", {"approved_by": "tests"}),
        ("GET", f"/suggestions/{quoted}/failures", None),
        ("GET", f"/jobs/{quoted}", None),
    ]:
        response = client.request(method, f"/v1/tenants/{GV}{path}", json=body, headers=key_headers(GV))
        problem(no_500(response), 404, "not_found")


def test_a_10_kb_api_key_is_401(client: TestClient) -> None:
    response = client.get(f"/v1/tenants/{GV}/datasets/students/versions", headers={"X-Api-Key": "k" * 10_240})
    problem(no_500(response), 401, "unauthorized")


# -- nothing was harmed -----------------------------------------------------------------------------------------


def test_zz_nothing_outside_this_modules_datasets_changed(
    api_db: str, before: Snapshot, through: dict[str, Pipeline], values: Values
) -> None:
    """Runs last (pytest keeps file order): every table, view, function, index and trigger of public and clean, with
    its owner, and every raw row not of this module's datasets, exactly as before the first test here."""
    after = snapshot(api_db)

    assert after.raw_records == before.raw_records
    assert after.catalog - before.catalog == set()
    assert before.catalog - after.catalog == set()
    assert ("relation r", "public", "raw_records", before_owner(before)) in after.catalog


def before_owner(before: Snapshot) -> str:
    return next(owner for kind, _, name, owner in before.catalog if kind == "relation r" and name == "raw_records")
