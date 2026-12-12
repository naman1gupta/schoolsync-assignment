"""Every error is problem+json, framework errors included; a 500 never shows a trace (A22)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from fastapi import FastAPI, Query
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.api.errors import install_error_handlers
from app.api.request_context import RequestContextMiddleware
from app.services import versions as versions_service
from tests.api.conftest import GV, key_headers, problem


def test_unknown_route_is_problem_json_404(client: TestClient) -> None:
    problem(client.get("/no/such/route"), 404, "not_found")
    problem(client.get("/v1/tenants/green_valley/no/such/route", headers=key_headers(GV)), 404, "not_found")


def test_wrong_method_is_problem_json_405(client: TestClient) -> None:
    response = client.post("/healthz")
    body = problem(response, 405, "method_not_allowed")
    assert response.headers["allow"] == "GET"
    assert "GET" in body["detail"]

    response = client.delete("/v1/tenants/green_valley/datasets/students/versions", headers=key_headers(GV))
    problem(response, 405, "method_not_allowed")


class Thing(BaseModel):
    name: str
    size: int


def small_app() -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)

    @app.post("/things")
    def create_thing(thing: Thing, limit: int = Query(default=100, ge=1, le=1000)) -> dict[str, int]:
        return {"limit": limit}

    app.add_middleware(RequestContextMiddleware)
    return app


def test_validation_422_lists_field_paths() -> None:
    with TestClient(small_app()) as client:
        response = client.post("/things?limit=5000", json={"name": 7})
    body = problem(response, 422, "invalid_request")

    paths = {error["path"] for error in body["errors"]}
    assert paths == {"body.name", "body.size", "query.limit"}
    assert all(error["message"] for error in body["errors"])
    assert "7" not in str(body["errors"])  # the client's input is not echoed back


def test_malformed_json_is_a_422_with_a_path() -> None:
    with TestClient(small_app()) as client:
        response = client.post("/things", content=b"{not json", headers={"Content-Type": "application/json"})
    body = problem(response, 422, "invalid_request")
    assert body["errors"][0]["path"].startswith("body")


def test_500_has_no_stack_trace(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, logs: Callable[[], list[dict[str, Any]]]
) -> None:
    """Through the real app (create_app: its middleware, tenancy and handlers), a service that fails unexpectedly
    answers a 500 problem with no trace; the trace goes to the log with the request_id."""

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("the database password is hunter2")

    monkeypatch.setattr(versions_service, "list_versions", boom)

    response = client.get(f"/v1/tenants/{GV}/datasets/students/versions", headers=key_headers(GV))
    body = problem(response, 500, "internal_error")

    assert "Traceback" not in response.text
    assert "hunter2" not in response.text
    errors = [line for line in logs() if line["level"] == "error"]
    assert len(errors) == 1
    assert errors[0]["request_id"] == body["request_id"]
    assert "RuntimeError: the database password is hunter2" in errors[0]["exception"]  # the trace is in the log
