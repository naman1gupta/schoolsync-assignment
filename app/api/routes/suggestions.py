"""Routes under /v1/tenants/{tenant}/suggestions. Thin: each hands the request to app.services.suggestions."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.body import RawBody
from app.api.deps import AppSettings, Pool, Tenant, tenant_context
from app.api.schemas import CheckName, FailuresPage, SuggestionResult
from app.services import suggestions as service

router = APIRouter(prefix="/v1/tenants/{tenant}", dependencies=[Depends(tenant_context)])


@router.post("/suggestions", status_code=201, response_model=SuggestionResult)
def create_suggestion(context: Tenant, pool: Pool, settings: AppSettings, body: RawBody) -> SuggestionResult:
    """201 for every decision: approved, needs_review or rejected."""
    return service.create(pool, context.tenant, body, store_limit=settings.failures_stored_per_check)


@router.get("/suggestions/{suggestion_id}", response_model=SuggestionResult)
def get_suggestion(context: Tenant, pool: Pool, suggestion_id: str) -> SuggestionResult:
    return service.get(pool, context.tenant, suggestion_id)


@router.post("/suggestions/{suggestion_id}/approve", response_model=SuggestionResult)
def approve_suggestion(
    context: Tenant, pool: Pool, settings: AppSettings, suggestion_id: str, body: RawBody
) -> SuggestionResult:
    return service.approve(pool, context.tenant, suggestion_id, body, store_limit=settings.failures_stored_per_check)


@router.get("/suggestions/{suggestion_id}/failures", response_model=FailuresPage)
def list_failures(
    context: Tenant,
    pool: Pool,
    suggestion_id: str,
    check: CheckName | None = None,
    column: str | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    cursor: str | None = None,
) -> FailuresPage:
    """Additive (docs/api-notes.md): every failing value of one check run, filtered by check and column, paged."""
    return service.failures(pool, context.tenant, suggestion_id, check=check, column=column, limit=limit, cursor=cursor)
