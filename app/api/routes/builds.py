"""Routes for builds, jobs, clean rows and rejected values. Thin: each hands the request to a service."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from starlette.responses import Response

from app.api.body import RawBody
from app.api.deps import Pool, Tenant, tenant_context
from app.api.schemas import BuildStarted, JobOut, RejectedPage
from app.services import builds, rows

router = APIRouter(prefix="/v1/tenants/{tenant}", dependencies=[Depends(tenant_context)])

Limit = Annotated[int, Query(ge=1, le=1000)]


@router.post("/datasets/{dataset}/builds", status_code=202, response_model=BuildStarted)
def start_build(context: Tenant, pool: Pool, dataset: str, body: RawBody) -> BuildStarted:
    """202 at once with the job_id; the worker runs the build (app/worker.py)."""
    return builds.start(pool, context.tenant, dataset, body)


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(context: Tenant, pool: Pool, job_id: str) -> JobOut:
    return builds.get_job(pool, context.tenant, job_id)


@router.get("/datasets/{dataset}/rows", response_class=Response)
def get_rows(
    context: Tenant,
    pool: Pool,
    dataset: str,
    version: int | None = None,
    limit: Limit = 100,
    cursor: str | None = None,
) -> Response:
    """Rendered by PostgreSQL and sent as it comes (app/services/rows.py), so decimals keep every digit."""
    return rows.rows(pool, context.tenant, dataset, version=version, limit=limit, cursor=cursor)


@router.get("/datasets/{dataset}/rejected", response_model=RejectedPage)
def get_rejected(
    context: Tenant,
    pool: Pool,
    dataset: str,
    version: int,
    limit: Limit = 100,
    cursor: str | None = None,
) -> RejectedPage:
    return rows.rejected(pool, context.tenant, dataset, version=version, limit=limit, cursor=cursor)
