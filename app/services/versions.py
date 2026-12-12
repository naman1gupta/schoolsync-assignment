"""Versions: listing for now; saving arrives with suggestions."""

from __future__ import annotations

from psycopg_pool import ConnectionPool

from app.api.errors import not_found
from app.api.schemas import VersionList, VersionSummary
from app.db import raw_records, versions


def list_versions(pool: ConnectionPool, tenant: str, dataset: str) -> VersionList:
    """Oldest first. 404 only when the tenant has neither raw rows nor saved versions for the dataset (A28)."""
    with pool.connection() as conn:
        saved = versions.list_versions(conn, tenant, dataset)
        if not saved and not raw_records.dataset_has_raw_rows(conn, tenant, dataset):
            raise not_found(
                f"There are no raw rows and no saved versions for dataset {dataset!r}. "
                "Check the name, or load the dataset's rows first."
            )
    return VersionList(
        dataset=dataset,
        versions=[VersionSummary.model_validate(row, from_attributes=True) for row in saved],
    )
