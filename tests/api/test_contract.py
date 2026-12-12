"""The contract: /openapi.yaml byte for byte and Swagger UI on it at /docs; the app serves exactly the contract's
operations (plus documented extras); and the response checker every api test runs through catches drift."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.errors import not_found
from app.config import ROOT
from tests.api.conftest import GV, key_headers
from tests.api.contract import PROBLEM, ContractViolationError, check_response, contract_operations
from tests.routes import our_routes


def test_openapi_yaml_is_the_contract_byte_for_byte(client: TestClient) -> None:
    response = client.get("/openapi.yaml")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/yaml"
    assert response.content == (ROOT / "openapi.yaml").read_bytes()
    assert client.get("/openapi.json").status_code == 404  # FastAPI's generated schema stays off


def test_docs_is_swagger_ui_reading_the_contract(client: TestClient) -> None:
    response = client.get("/docs")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "SwaggerUIBundle" in response.text
    assert "'/openapi.yaml'" in response.text
    assert "/openapi.json" not in response.text
    assert response.text.count("swagger-ui-dist@5.36.0/") == 2  # script and styles, both at the pinned release


# -- the app serves the contract's operations, and only those plus a few documented extras ----------------------

EXTRA_ROUTES = {
    ("GET", "/healthz"),  # docs/api-notes.md section 7
    ("GET", "/openapi.yaml"),  # section 9
    ("GET", "/docs"),  # section 9
}
# Contract operations later phases add. Delete each line as its route lands; the test then holds the app to it.
NOT_YET_BUILT = {
    ("POST", "/v1/tenants/{tenant}/suggestions"),
    ("GET", "/v1/tenants/{tenant}/suggestions/{suggestion_id}"),
    ("POST", "/v1/tenants/{tenant}/suggestions/{suggestion_id}/approve"),
    ("GET", "/v1/tenants/{tenant}/datasets/{dataset}/versions/{version}"),
    ("POST", "/v1/tenants/{tenant}/datasets/{dataset}/builds"),
    ("GET", "/v1/tenants/{tenant}/jobs/{job_id}"),
    ("GET", "/v1/tenants/{tenant}/datasets/{dataset}/rows"),
    ("GET", "/v1/tenants/{tenant}/datasets/{dataset}/rejected"),
    ("POST", "/v1/tenants/{tenant}/joins/check"),
    ("POST", "/v1/tenants/{tenant}/datasets/{dataset}/versions/{version}/activate"),
    ("POST", "/v1/tenants/{tenant}/datasets/{dataset}/versions/{version}/rollback"),
}


def declared_operations() -> set[tuple[str, str]]:
    """(METHOD, path) of every route our routers declare (app/api/routes)."""
    return {(method, route.path) for route in our_routes() for method in route.methods or () if method != "HEAD"}


def concrete(path: str) -> str:
    return path.replace("{tenant}", GV).replace("{version}", "1").replace("{", "").replace("}", "")


def routed(client: TestClient, method: str, path: str) -> bool:
    """Whether the app has a route for this operation: anything but the router's own 405, or its 404 for a path with
    no route (the generic not_found() body; our routes' 404s always say what is missing)."""
    response = client.request(method, concrete(path), headers=key_headers(GV), json={} if method == "POST" else None)
    if response.status_code == 405:
        return False
    return not (response.status_code == 404 and response.json()["detail"] == not_found().detail)


def test_the_routers_declare_exactly_the_contracts_operations() -> None:
    """Same (method, path) set as openapi.yaml, written the same way, plus the documented extras."""
    contract = contract_operations()

    assert contract >= NOT_YET_BUILT
    assert not EXTRA_ROUTES & contract
    assert declared_operations() == (contract - NOT_YET_BUILT) | EXTRA_ROUTES


def test_the_app_serves_every_declared_operation_and_none_of_the_rest(client: TestClient) -> None:
    """Each declared route is mounted in the app; each operation still to come is not (so NOT_YET_BUILT can't go
    stale: when a route lands, this fails until its line is deleted)."""
    assert [op for op in sorted(declared_operations()) if not routed(client, *op)] == []
    assert [op for op in sorted(NOT_YET_BUILT) if routed(client, *op)] == []


# -- the response checker catches drift -------------------------------------------------------------------------

SUGGESTIONS = "/v1/tenants/green_valley/suggestions"
CHECK: dict[str, Any] = {
    "check": "id_unique",
    "column": None,
    "passed": False,
    "checked": 3,
    "failed": 1,
    "failure_rate": 1 / 3,
    "sample_rows": [{"source_file": "a.csv", "source_row": 2}],
}
RESULT: dict[str, Any] = {
    "suggestion_id": "8e9f0e7a-5f7b-4a59-9d1c-0e8b3d2f4a10",
    "dataset": "students",
    "decision": "needs_review",
    "version": None,
    "change_type": "first_version",
    "checks": [CHECK],
}
PROBLEM_BODY: dict[str, Any] = {
    "type": "https://schoolsync.dev/problems/approval_blocked",
    "title": "Data checks still fail",
    "status": 409,
    "detail": "Fix it.",
    "request_id": "r1",
}


def fake(status: int, body: object, media: str = "application/json") -> httpx.Response:
    return httpx.Response(status, headers={"content-type": media}, content=json.dumps(body).encode())


ALLOWED = {
    "a suggestion result": ("POST", SUGGESTIONS, fake(201, RESULT)),
    "a problem with extension members": ("POST", SUGGESTIONS, fake(422, {**PROBLEM_BODY, "errors": []}, PROBLEM)),
    "a problem carrying a result": (
        "POST",
        f"{SUGGESTIONS}/x/approve",
        fake(409, {**PROBLEM_BODY, "result": RESULT}, PROBLEM),
    ),
    "an error the operation doesn't list, as a problem": ("GET", f"{SUGGESTIONS}/x", fake(405, PROBLEM_BODY, PROBLEM)),
    "version detail with changes": (
        "GET",
        "/v1/tenants/green_valley/datasets/students/versions/1",
        fake(
            200,
            {
                "dataset": "students",
                "version": 1,
                "change_type": "first_version",
                "columns": [
                    {"source_name": "A", "meaning": "other", "type": "text", "can_be_empty": True, "part_of_id": False}
                ],
                "created_at": "2026-12-12T10:00:00+00:00",
                "changes": "First version.",
            },
        ),
    ),
    "a failures page": (
        "GET",
        f"{SUGGESTIONS}/x/failures",
        fake(
            200,
            {
                "suggestion_id": "x",
                "run": 1,
                "items": [{"check": "type_cast", "column": "A", "source_file": "a", "source_row": 1, "value": None}],
                "next_cursor": None,
            },
        ),
    ),
    "YAML is not checked": ("GET", "/openapi.yaml", httpx.Response(200, headers={"content-type": "application/yaml"})),
}


@pytest.mark.parametrize(("method", "path", "response"), ALLOWED.values(), ids=ALLOWED.keys())
def test_the_checker_allows_what_the_contract_allows(method: str, path: str, response: httpx.Response) -> None:
    check_response(method, path, response)


REFUSED = {
    "an extra key in a check result": ("POST", SUGGESTIONS, fake(201, {**RESULT, "checks": [{**CHECK, "rows": 3}]})),
    "raw_id in sample_rows": (
        "POST",
        SUGGESTIONS,
        fake(
            201, {**RESULT, "checks": [{**CHECK, "sample_rows": [{"source_file": "a", "source_row": 2, "raw_id": 7}]}]}
        ),
    ),
    "a check result missing failure_rate": (
        "POST",
        SUGGESTIONS,
        fake(201, {**RESULT, "checks": [{k: v for k, v in CHECK.items() if k != "failure_rate"}]}),
    ),
    "an extra key in the result": ("POST", SUGGESTIONS, fake(201, {**RESULT, "reasons": []})),
    "an unknown decision": ("POST", SUGGESTIONS, fake(201, {**RESULT, "decision": "maybe"})),
    "a version as text": ("POST", SUGGESTIONS, fake(201, {**RESULT, "version": "1"})),
    "a drifted result inside a problem": (
        "POST",
        f"{SUGGESTIONS}/x/approve",
        fake(409, {**PROBLEM_BODY, "result": {**RESULT, "checks": [{**CHECK, "passed": "no"}]}}, PROBLEM),
    ),
    "a problem without detail": (
        "POST",
        SUGGESTIONS,
        fake(422, {k: v for k, v in PROBLEM_BODY.items() if k != "detail"}, PROBLEM),
    ),
    "an error that is not a problem": ("POST", SUGGESTIONS, fake(500, {"error": "boom"})),
    "a success status the contract doesn't list": ("POST", SUGGESTIONS, fake(200, RESULT)),
    "a problem body where JSON is documented": ("POST", SUGGESTIONS, fake(201, PROBLEM_BODY, PROBLEM)),
    "an extra key in a versions-list item": (
        "GET",
        "/v1/tenants/green_valley/datasets/students/versions",
        fake(
            200,
            {
                "dataset": "students",
                "versions": [{"version": 1, "change_type": "first_version", "created_at": "x", "by": "y"}],
            },
        ),
    ),
}


@pytest.mark.parametrize(("method", "path", "response"), REFUSED.values(), ids=REFUSED.keys())
def test_the_checker_refuses_drift(method: str, path: str, response: httpx.Response) -> None:
    with pytest.raises(ContractViolationError):
        check_response(method, path, response)
