"""The real app, in-process, on TEST_DATABASE_URL: reset, migrated and given a few raw rows.

`client` is a ContractClient (tests/api/contract.py): every response any api test receives is also checked against
openapi.yaml, strictly.
"""

from __future__ import annotations

import io
import json
import logging
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app.api.problem_codes import PROBLEM_CODES
from app.config import ROOT, Settings
from app.logging import JsonFormatter
from app.main import create_app
from scripts import testdb
from tests.api.contract import ContractClient

GV, SR = "green_valley", "sunrise"
KEYS = {tenant: key for key, tenant in json.loads((ROOT / "seed" / "tenants.json").read_text()).items()}
PROBLEM = "application/problem+json"

RAW_ROWS = [
    (GV, "students", "students.csv", 1, {"Roll_No": "000001", "Name": "Asha"}),
    (GV, "students", "students.csv", 2, {"Roll_No": "000002", "Name": "Ravi"}),
    (SR, "students", "Sunrise Students.xlsx", 1, {"Admission No": "SR-1", "Name": "Meera"}),
]


@pytest.fixture(scope="session")
def api_db() -> str:
    try:
        url = testdb.get_test_database_url()
    except testdb.NotATestDatabaseError as exc:
        pytest.exit(f"API tests can't run: {exc}", returncode=2)
    testdb.reset(url)
    testdb.migrate(url)
    with psycopg.connect(url, autocommit=True) as conn, conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)"
            " VALUES (%s, %s, %s, %s, %s)",
            [(t, d, f, r, Jsonb(data)) for t, d, f, r, data in RAW_ROWS],
        )
    return url


@pytest.fixture(scope="package")
def app(api_db: str) -> FastAPI:
    return create_app(Settings(_env_file=None, database_url=api_db, log_level="INFO", job_poll_s=0.02))


@pytest.fixture(scope="package")
def client(app: FastAPI) -> Iterator[TestClient]:
    """The app with its lifespan running: schema check, pool and build worker. Package-scoped, so the worker stops
    when tests/api ends: left running, it would claim the jobs that tests/db queue and run by hand."""
    with ContractClient(app) as test_client:
        yield test_client


def key_headers(tenant: str, **more: str) -> dict[str, str]:
    return {"X-Api-Key": KEYS[tenant], **more}


def problem(response: Any, status: int, code: str) -> dict[str, Any]:
    """Assert `response` is the problem we expect and return its body."""
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == PROBLEM
    body: dict[str, Any] = response.json()
    assert body["type"] == f"https://schoolsync.dev/problems/{code}"
    assert body["status"] == status
    assert body["title"] == PROBLEM_CODES[code].title
    assert body["detail"]
    assert body["request_id"] == response.headers["x-request-id"]
    return body


@pytest.fixture
def logs() -> Iterator[Callable[[], list[dict[str, Any]]]]:
    """Every log line written during the test, each parsed as JSON (so a line that isn't JSON fails the test)."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    previous_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    try:
        yield lambda: [json.loads(line) for line in stream.getvalue().splitlines()]
    finally:
        root.removeHandler(handler)
        root.setLevel(previous_level)


# -- suggestions ------------------------------------------------------------------------------------------------

Row = dict[str, str | None] | tuple[str, int, dict[str, str | None]]


def add_rows(url: str, tenant: str, dataset: str, rows: list[Row]) -> None:
    """Insert raw rows: dicts (source_file test.csv, rows numbered from 1) or (source_file, source_row, dict)."""
    data = []
    for number, row in enumerate(rows, 1):
        source_file, source_row, values = row if isinstance(row, tuple) else ("test.csv", number, row)
        data.append((tenant, dataset, source_file, source_row, Jsonb(values)))
    with psycopg.connect(url, autocommit=True) as conn, conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)"
            " VALUES (%s, %s, %s, %s, %s)",
            data,
        )


@pytest.fixture
def make_dataset(api_db: str) -> Callable[..., str]:
    """A new dataset of raw rows under a name no other test uses; returns the name."""

    def make(rows: list[Row], tenant: str = GV) -> str:
        name = f"t_{uuid.uuid4().hex[:16]}"
        add_rows(api_db, tenant, name, rows)
        return name

    return make


def col(source: str, meaning: str, typ: str = "text", empty: bool = False, pid: bool = False, **extra: Any) -> dict:
    """A suggested column, as the public kit writes one."""
    return {
        "source_name": source,
        "meaning": meaning,
        "type": typ,
        "can_be_empty": empty,
        "part_of_id": pid,
        "confidence": 0.9,
        **extra,
    }


def suggest(client: TestClient, dataset: str, columns: list[dict], tenant: str = GV) -> dict[str, Any]:
    response = client.post(
        f"/v1/tenants/{tenant}/suggestions", json={"dataset": dataset, "columns": columns}, headers=key_headers(tenant)
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def approve(
    client: TestClient, suggestion_id: str, columns: list[dict[str, Any]] | None = None, tenant: str = GV
) -> Any:
    """The response of approving, whatever its status."""
    body: dict[str, Any] = {"approved_by": "tests"}
    if columns is not None:
        body["columns"] = columns
    return client.post(
        f"/v1/tenants/{tenant}/suggestions/{suggestion_id}/approve", json=body, headers=key_headers(tenant)
    )


def check(result: dict[str, Any], name: str, column: str | None = None) -> dict[str, Any]:
    found = [c for c in result["checks"] if c["check"] == name and c["column"] == column]
    assert len(found) == 1, (name, column, result["checks"])
    return found[0]


def failing(result: dict[str, Any]) -> set[tuple[str, str | None]]:
    return {(c["check"], c["column"]) for c in result["checks"] if not c["passed"]}


# -- versions and builds ----------------------------------------------------------------------------------------


def save_version(
    client: TestClient,
    dataset: str,
    columns: list[dict[str, Any]],
    tenant: str = GV,
    overrides: list[dict[str, Any]] | None = None,
) -> int:
    """Suggest, approve if a person is needed, and return the saved version."""
    result = suggest(client, dataset, columns, tenant)
    if result["decision"] != "approved":
        response = approve(client, result["suggestion_id"], overrides or [], tenant)
        assert response.status_code == 200, response.text
        result = response.json()
    assert result["decision"] == "approved", result
    version: int = result["version"]
    return version


def start_build(client: TestClient, dataset: str, version: object, tenant: str = GV) -> Any:
    return client.post(
        f"/v1/tenants/{tenant}/datasets/{dataset}/builds", json={"version": version}, headers=key_headers(tenant)
    )


def wait_for_job(client: TestClient, job_id: str, tenant: str = GV, timeout_s: float = 30) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while True:
        response = client.get(f"/v1/tenants/{tenant}/jobs/{job_id}", headers=key_headers(tenant))
        assert response.status_code == 200, response.text
        job: dict[str, Any] = response.json()
        if job["status"] in ("succeeded", "failed"):
            return job
        assert time.monotonic() < deadline, f"job {job_id} still {job['status']}"
        time.sleep(0.02)


def build(client: TestClient, dataset: str, version: int, tenant: str = GV) -> dict[str, Any]:
    """Start a build, wait for the worker to finish it, and return the job."""
    response = start_build(client, dataset, version, tenant)
    assert response.status_code == 202, response.text
    return wait_for_job(client, response.json()["job_id"], tenant)


def read(client: TestClient, dataset: str, what: str = "rows", tenant: str = GV, **query: Any) -> Any:
    """GET .../rows or .../rejected with these query parameters (None values left out)."""
    params = {name: value for name, value in query.items() if value is not None}
    return client.get(f"/v1/tenants/{tenant}/datasets/{dataset}/{what}", params=params, headers=key_headers(tenant))
