"""Versions: the list of a dataset's saved versions, and one version in full. Saving is in app.services.suggestions.

A dataset name that breaks the contract's pattern (^[a-z][a-z0-9_]{0,62}$) can never have rows or versions, so it is a
404 at once, without a query. That also keeps text PostgreSQL can't hold (a NUL) away from the database.
"""

from __future__ import annotations

from psycopg_pool import ConnectionPool

from app.db import datasets, raw_records, versions
from app.domain.design import column_json, is_dataset_name
from app.schemas import VersionDetail, VersionList, VersionSummary
from app.services.errors import ServiceError, not_found


def _no_dataset(dataset: str) -> ServiceError:
    return not_found(
        f"There are no raw rows and no saved versions for dataset {dataset!r}. "
        "Check the name, or load the dataset's rows first."
    )


def list_versions(pool: ConnectionPool, tenant: str, dataset: str) -> VersionList:
    """Oldest first. 404 only when the tenant has neither raw rows nor saved versions for the dataset (A28)."""
    if not is_dataset_name(dataset):
        raise _no_dataset(dataset)
    with pool.connection() as conn:
        saved = versions.list_versions(conn, tenant, dataset)
        if not saved and not raw_records.dataset_has_raw_rows(conn, tenant, dataset):
            raise _no_dataset(dataset)
    return VersionList(
        dataset=dataset,
        versions=[VersionSummary.model_validate(row, from_attributes=True) for row in saved],
    )


def get_version(pool: ConnectionPool, tenant: str, dataset: str, version: int) -> VersionDetail:
    """One saved version: its columns in the order of the suggestion that made it, without confidence (A9), and
    `changes`, what it changed in words."""
    if not is_dataset_name(dataset):
        raise _no_dataset(dataset)
    with pool.connection() as conn:
        dataset_id = datasets.find(conn, tenant, dataset)
        saved = None if dataset_id is None else versions.get(conn, tenant, dataset_id, version)
    if saved is None:
        raise not_found(
            f"Dataset {dataset!r} has no version {version}. "
            f"GET /v1/tenants/{tenant}/datasets/{dataset}/versions lists the versions it has."
        )
    return VersionDetail(
        dataset=dataset,
        version=saved.version,
        change_type=saved.change_type,
        columns=[column_json(column, design_only=True) for column in saved.columns],
        created_at=saved.created_at,
        changes=saved.changes,
    )
