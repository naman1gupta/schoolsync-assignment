"""Routes for builds, jobs, clean rows and rejected values. Thin: each hands the request to a service."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from starlette.responses import Response

from app.api.body import RawBody, parse_json
from app.api.deps import Pool, Tenant, tenant_context
from app.api.errors import Problem
from app.domain.design import json_integer
from app.schemas import BuildStarted, JobOut, RejectedPage
from app.services import builds, rows

router = APIRouter(prefix="/v1/tenants/{tenant}", dependencies=[Depends(tenant_context)])

Limit = Annotated[int, Query(ge=1, le=1000)]


def version_from(body: bytes) -> int:
    """{"version": integer}. An integer is what JSON Schema calls one: 3 or 3.0, but not 3.5, "3" or true (A36)."""
    payload = parse_json(body)
    problem = None
    if not isinstance(payload, dict):
        problem = ("body", "must be a JSON object with an integer version")
    elif "version" not in payload or payload["version"] is None:
        problem = ("body.version", "is required")
    else:
        version = json_integer(payload["version"])
        if version is None:
            problem = ("body.version", "must be an integer")
        else:
            return version
    path, message = problem
    raise Problem(
        "invalid_request",
        'Send {"version": <integer>}, the version to build.',
        extra={"errors": [{"path": path, "message": message}]},
    )


@router.post("/datasets/{dataset}/builds", status_code=202, response_model=BuildStarted)
def start_build(context: Tenant, pool: Pool, dataset: str, body: RawBody) -> BuildStarted:
    """202 at once with the job_id; the worker runs the build (app/worker.py)."""
    return builds.start(pool, context.tenant, dataset, version_from(body))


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
    page = rows.rows(pool, context.tenant, dataset, version=version, limit=limit, cursor=cursor)
    return Response(page, media_type="application/json")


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
