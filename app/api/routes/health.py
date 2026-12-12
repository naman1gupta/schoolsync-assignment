"""GET /healthz: no API key; healthy only if the database answers (assumption A27)."""

from __future__ import annotations

import logging

import psycopg
from fastapi import APIRouter

from app.api.deps import Pool
from app.api.errors import Problem
from app.api.schemas import Health

router = APIRouter()
logger = logging.getLogger("schoolsync.health")


@router.get("/healthz", response_model=Health)
def healthz(pool: Pool) -> Health:
    try:
        with pool.connection(timeout=2) as conn:
            conn.execute("SELECT 1")
    except psycopg.Error as exc:
        logger.warning("health check failed: %s", type(exc).__name__)
        raise Problem(
            503,
            "database_unavailable",
            "Database unavailable",
            "The service can't reach its database. Try again shortly.",
        ) from exc
    return Health(status="ok")
