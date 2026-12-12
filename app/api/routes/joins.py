"""Route for join checks. Thin: the body is parsed into a JoinRequest (a 422 before any lookup, A41) and handed to
app.services.joins."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.body import RawBody, parse_body
from app.api.deps import Pool, Tenant, tenant_context
from app.domain.joins import parse_join_request
from app.schemas import JoinCheckOut
from app.services import joins

router = APIRouter(prefix="/v1/tenants/{tenant}", dependencies=[Depends(tenant_context)])


@router.post("/joins/check", response_model=JoinCheckOut)
def check_join(context: Tenant, pool: Pool, body: RawBody) -> JoinCheckOut:
    """200 with the eight counts and flags; the evidence goes to the log line."""
    request = parse_body(body, parse_join_request, "invalid_request", "join check")
    return joins.check(pool, context.tenant, request)
