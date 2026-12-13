"""The app factory: settings, logging, middleware, error handlers, routes, and the lifespan that opens the pool and
starts the build worker.

Requests pass through, outermost first:
    RequestContextMiddleware  request id, one access log line, last-resort 500
    TenancyMiddleware         401 / 404 for /v1/tenants/..., before routing and body parsing
    FastAPI                   routing, validation (422), handlers; errors become problem+json

Run it with `make run` (python -m app), or `uvicorn app.main:create_app --factory`.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.errors import install_error_handlers
from app.api.request_context import RequestContextMiddleware
from app.api.routes import builds, contract, health, joins, suggestions, versions
from app.api.tenancy import TenancyMiddleware, TenantKeys
from app.config import Settings, get_settings
from app.db.migrations import ensure_schema_current
from app.db.pool import open_pool
from app.logging import configure_logging
from app.worker import Worker

logger = logging.getLogger("schoolsync")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    keys = TenantKeys.from_file(settings.tenants_file)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Blocking calls, once, before the first request: refuse an unmigrated database, open the pool, start the
        # worker. On the way out: stop the worker first (a running build gets a grace period), then the pool.
        ensure_schema_current(settings.database_url)
        app.state.pool = open_pool(settings)
        worker = Worker(settings)
        worker.start()
        app.state.worker = worker
        logger.info("started", extra={"fields": {"school_groups": sorted(keys.tenants)}})
        try:
            yield
        finally:
            worker.stop()
            app.state.pool.close()
            logger.info("stopped")

    # openapi.yaml is the contract; FastAPI's generated schema would be a second, different one. The contract itself
    # is served at /openapi.yaml, with Swagger UI on it at /docs (app/api/routes/contract.py).
    app = FastAPI(title="SchoolSync", lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)
    app.state.settings = settings
    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(contract.router)
    app.include_router(suggestions.router)
    app.include_router(versions.router)
    app.include_router(builds.router)
    app.include_router(joins.router)
    # The middleware added last runs first.
    app.add_middleware(TenancyMiddleware, keys=keys)
    app.add_middleware(RequestContextMiddleware)
    return app
