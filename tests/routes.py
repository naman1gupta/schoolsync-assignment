"""Every route our routers declare, for tests that must cover each one (tenancy, architecture)."""

from __future__ import annotations

import importlib
import pkgutil

from fastapi import FastAPI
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


def served_routes(app: FastAPI) -> set[tuple[str, str]]:
    """(method, path) of every route the app serves, walked from app.routes. FastAPI 0.168 wraps each included router
    (an `_IncludedRouter` exposing effective_route_contexts()); any other route type fails here, so an upgrade that
    changes this can't quietly empty the list."""
    served: set[tuple[str, str]] = set()
    for route in app.routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if isinstance(route, APIRoute):
            served |= {(method, route.path) for method in route.methods or ()}
        elif callable(contexts):
            served |= {(method, context.path) for context in contexts() for method in context.methods or ()}
        else:
            raise TypeError(f"don't know how to list the routes of {type(route).__name__}")
    return served
