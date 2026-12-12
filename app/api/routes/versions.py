"""Routes under /v1/tenants/{tenant}/datasets/{dataset}/versions."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import Pool, Tenant, tenant_context
from app.api.schemas import VersionDetail, VersionList
from app.services import versions as service

# Every tenant router takes tenant_context as a router dependency, so no route under it can skip the check that
# the tenancy middleware resolved this request's school group.
router = APIRouter(prefix="/v1/tenants/{tenant}", dependencies=[Depends(tenant_context)])


@router.get("/datasets/{dataset}/versions", response_model=VersionList)
def list_versions(context: Tenant, pool: Pool, dataset: str) -> VersionList:
    return service.list_versions(pool, context.tenant, dataset)


@router.get("/datasets/{dataset}/versions/{version}", response_model=VersionDetail)
def get_version(context: Tenant, pool: Pool, dataset: str, version: int) -> VersionDetail:
    return service.get_version(pool, context.tenant, dataset, version)
