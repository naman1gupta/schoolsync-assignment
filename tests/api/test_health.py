"""GET /healthz: no key, and healthy only when the database answers (assumption A27)."""

from __future__ import annotations

import psycopg
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.api.conftest import problem


class BrokenPool:
    def connection(self, timeout: float | None = None) -> None:
        raise psycopg.OperationalError("connection refused")


def test_healthz_needs_no_key_and_checks_the_database(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_healthz_is_503_when_the_database_is_down(client: TestClient, app: FastAPI) -> None:
    # Swapped by hand: monkeypatch can't see that State keeps attributes in a dict, and would delete the pool.
    real_pool = app.state.pool
    app.state.pool = BrokenPool()
    try:
        problem(client.get("/healthz"), 503, "database_unavailable")
    finally:
        app.state.pool = real_pool
