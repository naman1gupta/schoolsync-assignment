"""Layering rules the code must keep (E1, E5)."""

from __future__ import annotations

import ast

from fastapi.dependencies.models import Dependant

from app.api.deps import tenant_context
from app.config import ROOT
from tests.routes import tenant_routes

# app/domain holds the pure rules: nothing in it may touch the database, the network, files or the web layer.
FORBIDDEN_IN_DOMAIN = (
    "psycopg",
    "psycopg_pool",
    "fastapi",
    "starlette",
    "httpx",
    "socket",
    "subprocess",
    "app.db",
    "app.api",
    "app.services",
    "app.worker",
    "app.main",
)


# app/services and the worker hold the use cases: they raise ServiceError and return plain values or the contract's
# models (app/schemas.py), and never touch the web layer, so they run the same from a route, the worker or a test.
FORBIDDEN_IN_SERVICES = ("fastapi", "starlette", "app.api", "app.main")


def imported_modules(source: str) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def test_domain_imports_no_io() -> None:
    offenders = {
        f"{path.relative_to(ROOT)}: {module}"
        for path in (ROOT / "app" / "domain").rglob("*.py")
        for module in imported_modules(path.read_text(encoding="utf-8"))
        if any(module == banned or module.startswith(banned + ".") for banned in FORBIDDEN_IN_DOMAIN)
    }
    assert offenders == set()


def test_services_and_the_worker_import_no_web_layer() -> None:
    files = [*(ROOT / "app" / "services").rglob("*.py"), ROOT / "app" / "worker.py"]
    offenders = {
        f"{path.relative_to(ROOT)}: {module}"
        for path in files
        for module in imported_modules(path.read_text(encoding="utf-8"))
        if any(module == banned or module.startswith(banned + ".") for banned in FORBIDDEN_IN_SERVICES)
    }
    assert len(files) > 5  # not vacuous
    assert offenders == set()


def _calls(dependant: Dependant) -> set[object]:
    found: set[object] = set()
    for sub in dependant.dependencies:
        found.add(sub.call)
        found |= _calls(sub)
    return found


def test_every_tenant_route_takes_the_tenant_context() -> None:
    """A route under /v1/tenants/{tenant} that skipped tenant_context could forget which group is asking."""
    routes = tenant_routes()

    assert routes, "expected at least one tenant route"
    for route in routes:
        assert route.path.startswith("/v1/tenants/{tenant}/"), route.path
        assert tenant_context in _calls(route.dependant), route.path
