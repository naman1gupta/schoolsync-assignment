"""What routes receive: the TenantContext the tenancy middleware resolved, and the connection pool.

This module never decides tenancy; app/api/tenancy.py does. If a tenant route runs without the middleware having
resolved a context for the same tenant, that is a bug in our wiring, so it fails loudly (500) instead of guessing.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request
from psycopg_pool import ConnectionPool

from app.api.tenancy import STATE_KEY, TenantContext
from app.config import Settings


class TenancyNotResolvedError(RuntimeError):
    """A tenant route ran without the tenancy middleware's context: a wiring bug, never a client error."""


def tenant_context(request: Request, tenant: str) -> TenantContext:
    context = request.scope.get("state", {}).get(STATE_KEY)
    if not isinstance(context, TenantContext) or context.tenant != tenant:
        raise TenancyNotResolvedError(f"no tenant context for {request.url.path}: is TenancyMiddleware installed?")
    return context


def connection_pool(request: Request) -> ConnectionPool:
    pool: ConnectionPool = request.app.state.pool
    return pool


Tenant = Annotated[TenantContext, Depends(tenant_context)]
Pool = Annotated[ConnectionPool, Depends(connection_pool)]


def app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


AppSettings = Annotated[Settings, Depends(app_settings)]
