"""Tenancy: 401, then 404, then 422, decided by one middleware before routing (ADR 0001 decision 6, A14, A21)."""

from __future__ import annotations

import re
from typing import Any

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.api.deps import Tenant, tenant_context
from app.api.errors import install_error_handlers
from app.api.request_context import RequestContextMiddleware
from app.api.tenancy import TenancyMiddleware, TenantKeys
from tests.api.conftest import GV, KEYS, SR, key_headers, problem
from tests.logcheck import NO_TENANCY_MIDDLEWARE
from tests.routes import tenant_routes

VERSIONS = "/v1/tenants/{tenant}/datasets/students/versions"


def without_request_id(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k != "request_id"}


def test_missing_key_is_401(client: TestClient) -> None:
    problem(client.get(VERSIONS.format(tenant=GV)), 401, "unauthorized")


@pytest.mark.parametrize("key", ["", "gv_live_0000000000", KEYS[GV] + "x", KEYS[GV].upper()])
def test_unknown_or_empty_key_is_401(client: TestClient, key: str) -> None:
    problem(client.get(VERSIONS.format(tenant=GV), headers={"X-Api-Key": key}), 401, "unauthorized")


def test_a_key_sent_twice_is_401(client: TestClient) -> None:
    headers = [("X-Api-Key", KEYS[GV]), ("X-Api-Key", KEYS[GV])]
    problem(client.get(VERSIONS.format(tenant=GV), headers=headers), 401, "unauthorized")


def test_own_path_reaches_the_route(client: TestClient) -> None:
    response = client.get(VERSIONS.format(tenant=GV), headers=key_headers(GV))
    assert response.status_code == 200, response.text


def test_other_tenants_path_is_404(client: TestClient) -> None:
    problem(client.get(VERSIONS.format(tenant=SR), headers=key_headers(GV)), 404, "not_found")
    problem(client.get(VERSIONS.format(tenant=GV), headers=key_headers(SR)), 404, "not_found")


def test_other_tenants_404_is_identical_to_an_unknown_tenants_404(client: TestClient) -> None:
    other_group = client.get(VERSIONS.format(tenant=SR), headers=key_headers(GV))
    no_such_group = client.get(VERSIONS.format(tenant="no_such_group"), headers=key_headers(GV))

    assert other_group.status_code == no_such_group.status_code == 404
    assert other_group.headers["content-type"] == no_such_group.headers["content-type"]
    assert without_request_id(other_group.json()) == without_request_id(no_such_group.json())


def assert_the_one_404(client: TestClient, method: str, path: str) -> None:
    """Green Valley's key and a malformed JSON body: whatever the path, the answer is the one 404."""
    reference = client.get(VERSIONS.format(tenant=SR), headers=key_headers(GV)).json()
    response = client.request(
        method, path, content=b"{not json", headers=key_headers(GV, **{"Content-Type": "application/json"})
    )
    body = problem(response, 404, "not_found")
    assert without_request_id(body) == without_request_id(reference)


def on_sunrises_path(template: str) -> str:
    """A route's path with Sunrise as the school group and a made-up value for every other parameter."""
    return re.sub(r"\{(\w+)\}", lambda m: SR if m.group(1) == "tenant" else "x1", template)


@pytest.mark.parametrize(
    ("method", "path"),
    sorted((method, on_sunrises_path(route.path)) for route in tenant_routes() for method in route.methods or ()),
)
def test_every_route_gives_the_same_404_for_another_group(client: TestClient, method: str, path: str) -> None:
    """Every route we serve, found from the routers themselves, so each new endpoint is covered (R17)."""
    assert_the_one_404(client, method, path)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/v1/tenants/sunrise/suggestions"),
        ("POST", "/v1/tenants/sunrise/datasets/students/builds"),
        ("GET", "/v1/tenants/sunrise/no/such/route"),
        ("DELETE", "/v1/tenants/sunrise/datasets/students/versions"),
        ("GET", "/v1/tenants/Green_Valley/datasets/students/versions"),  # school group ids are case-sensitive
    ],
)
def test_unknown_route_on_another_tenants_path_is_404(client: TestClient, method: str, path: str) -> None:
    """Routes that don't exist (yet), wrong methods, a differently-cased group: nothing past the 404 shows."""
    assert_the_one_404(client, method, path)


def test_behind_a_root_path_tenancy_still_applies(app: FastAPI) -> None:
    """Mounted under /api by a proxy, the middleware judges the same path the router matches (A21)."""
    rooted = TestClient(app, root_path="/api")  # no `with`: shares the session client's pool and lifespan
    path = "/api/v1/tenants/sunrise/datasets/students/versions"

    assert rooted.get(path, headers=key_headers(SR)).status_code == 200
    problem(rooted.get(path, headers=key_headers(GV)), 404, "not_found")
    problem(rooted.get(path), 401, "unauthorized")


def test_malformed_json_on_another_tenants_path_is_404(client: TestClient) -> None:
    response = client.post(
        "/v1/tenants/sunrise/suggestions",
        content=b'{"dataset": ',
        headers=key_headers(GV, **{"Content-Type": "application/json"}),
    )
    problem(response, 404, "not_found")


# -- The order itself, on a small app with a POST route and the same middleware and handlers ------------------


class Thing(BaseModel):
    name: str


def ordering_app() -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)
    router = APIRouter(prefix="/v1/tenants/{tenant}", dependencies=[Depends(tenant_context)])

    @router.post("/things")
    def create_thing(context: Tenant, thing: Thing) -> dict[str, str]:
        return {"tenant": context.tenant, "name": thing.name}

    app.include_router(router)
    app.add_middleware(TenancyMiddleware, keys=TenantKeys({"key-gv": GV}))
    app.add_middleware(RequestContextMiddleware)
    return app


@pytest.mark.parametrize(
    ("key", "tenant", "status", "code"),
    [
        (None, GV, 401, "unauthorized"),
        ("wrong", GV, 401, "unauthorized"),
        ("key-gv", SR, 404, "not_found"),
        ("key-gv", GV, 422, "invalid_request"),
    ],
)
def test_errors_come_in_the_order_401_then_404_then_422(key: str | None, tenant: str, status: int, code: str) -> None:
    headers = {"Content-Type": "application/json"} | ({"X-Api-Key": key} if key else {})
    with TestClient(ordering_app()) as client:
        response = client.post(f"/v1/tenants/{tenant}/things", content=b"{not json", headers=headers)
    problem(response, status, code)


def test_a_valid_request_on_the_own_path_reaches_the_route() -> None:
    with TestClient(ordering_app()) as client:
        response = client.post("/v1/tenants/green_valley/things", json={"name": "x"}, headers={"X-Api-Key": "key-gv"})
    assert response.json() == {"tenant": GV, "name": "x"}


def test_a_tenant_route_without_the_middleware_fails_loudly() -> None:
    """Forgetting the middleware is a wiring bug: a 500, never a request served without a school group."""
    app = FastAPI()
    install_error_handlers(app)
    router = APIRouter(prefix="/v1/tenants/{tenant}", dependencies=[Depends(tenant_context)])

    @router.get("/things")
    def list_things(context: Tenant) -> dict[str, str]:
        return {"tenant": context.tenant}

    app.include_router(router)
    app.add_middleware(RequestContextMiddleware)
    with TestClient(app) as client:
        headers = {"X-Api-Key": "anything", "X-Request-ID": f"{NO_TENANCY_MIDDLEWARE}1"}  # tenant null on purpose
        response = client.get("/v1/tenants/green_valley/things", headers=headers)
    problem(response, 500, "internal_error")
