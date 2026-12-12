"""Route for join checks. Thin: the body goes to the service as bytes, so it answers in the contract's order (A41)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.body import RawBody
from app.api.deps import Pool, Tenant, tenant_context
from app.api.schemas import JoinCheckOut
from app.services import joins

router = APIRouter(prefix="/v1/tenants/{tenant}", dependencies=[Depends(tenant_context)])


@router.post("/joins/check", response_model=JoinCheckOut)
def check_join(context: Tenant, pool: Pool, body: RawBody) -> JoinCheckOut:
    """200 with the eight counts and flags; the evidence goes to the log line."""
    return joins.check(pool, context.tenant, body)
