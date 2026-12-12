"""The real app, in-process, on TEST_DATABASE_URL: reset, migrated and given a few raw rows.

`client` is a ContractClient (tests/api/contract.py): every response any api test receives is also checked against
openapi.yaml, strictly.
"""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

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


@pytest.fixture(scope="session")
def app(api_db: str) -> FastAPI:
    return create_app(Settings(_env_file=None, database_url=api_db, log_level="INFO"))


@pytest.fixture(scope="session")
def client(app: FastAPI) -> Iterator[TestClient]:
    with ContractClient(app) as test_client:  # runs the lifespan: schema check, then the pool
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
    assert body["title"]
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
