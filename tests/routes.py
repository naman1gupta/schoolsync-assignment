"""Every route our routers declare, for tests that must cover each one (tenancy, architecture)."""

from __future__ import annotations

import importlib
import pkgutil

from fastapi.routing import APIRoute, APIRouter

import app.api.routes as routes_package


def our_routes() -> list[APIRoute]:
    """Every route of every router in app/api/routes."""
    routes: list[APIRoute] = []
    for module_info in pkgutil.iter_modules(routes_package.__path__):
        module = importlib.import_module(f"{routes_package.__name__}.{module_info.name}")
        router = getattr(module, "router", None)
        if isinstance(router, APIRouter):
            routes += [route for route in router.routes if isinstance(route, APIRoute)]
    return routes


def tenant_routes() -> list[APIRoute]:
    return [route for route in our_routes() if route.path.startswith("/v1/tenants")]
