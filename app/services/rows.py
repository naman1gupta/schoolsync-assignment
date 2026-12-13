"""Reading built versions: GET .../rows and GET .../rejected.

The order of answers (A14, A16): FastAPI's own 422s (version not an integer, limit outside 1 to 1000,
a missing version on /rejected), then a bad cursor or a cursor that contradicts the request (422), then an unknown
dataset or version (404), then a version with no completed build (409 not_built).

A cursor pins the dataset and version it was made for (A16). When the request names no version, the cursor's
version is read, so a client paging through the default version keeps reading the same one even if another becomes the
default meanwhile. When it names a different one, or the cursor was made for another dataset, that is a 422.

GET /rows is rendered by PostgreSQL (app/db/clean.py) and sent as it comes: the page is assembled from each row's JSON
text, so a numeric such as 12345678901234567890.123456789 reaches the client with every digit.
"""

from __future__ import annotations

import json

import psycopg
from psycopg_pool import ConnectionPool

from app.db import clean, datasets, raw_records, versions
from app.domain.cursors import (
    InvalidCursor,
    RejectedCursor,
    RowsCursor,
    decode_rejected_cursor,
    decode_rows_cursor,
    encode_cursor,
)
from app.domain.design import is_dataset_name
from app.schemas import RejectedItem, RejectedPage
from app.services.errors import ServiceError, invalid_cursor, not_found


def _no_dataset(dataset: str) -> ServiceError:
    return not_found(
        f"There are no raw rows and no saved versions for dataset {dataset!r}. "
        "Check the name, or load the dataset's rows first."
    )


def _unknown_version(tenant: str, dataset: str, version: int) -> ServiceError:
    return not_found(
        f"Dataset {dataset!r} has no version {version}. "
        f"GET /v1/tenants/{tenant}/datasets/{dataset}/versions lists the versions it has."
    )


def not_built(tenant: str, dataset: str, version: int | None) -> ServiceError:
    what = f"Version {version} of dataset {dataset!r} has" if version is not None else f"Dataset {dataset!r} has"
    which = version if version is not None else "<version>"
    return ServiceError(
        "not_built",
        f"{what} no completed build yet. Build it with POST /v1/tenants/{tenant}/datasets/{dataset}/builds "
        f'{{"version": {which}}}, wait for the job to succeed, then read again.',
    )


def _same_dataset(dataset: str, cursor_dataset: str) -> None:
    if cursor_dataset != dataset:
        raise invalid_cursor("it was made for another dataset")


def _pinned_version(version: int | None, cursor_version: int | None) -> int | None:
    if version is not None and cursor_version is not None and version != cursor_version:
        raise invalid_cursor(f"it was made for version {cursor_version}, not version {version}")
    return version if version is not None else cursor_version


def _resolve(conn: psycopg.Connection, tenant: str, dataset: str, version: int | None) -> tuple[int, int]:
    """(dataset_id, version) to read: the version named (404 if unknown, 409 if not built), or the default."""
    dataset_id = datasets.find(conn, tenant, dataset)
    if dataset_id is None:
        if version is not None or not raw_records.dataset_has_raw_rows(conn, tenant, dataset):
            raise _no_dataset(dataset) if version is None else _unknown_version(tenant, dataset, version)
        raise not_built(tenant, dataset, None)
    if version is None:
        version = clean.default_version(conn, tenant, dataset_id)
        if version is None:
            raise not_built(tenant, dataset, None)
        return dataset_id, version
    if versions.get(conn, tenant, dataset_id, version) is None:
        raise _unknown_version(tenant, dataset, version)
    if not clean.is_built(conn, tenant, dataset_id, version):
        raise not_built(tenant, dataset, version)
    return dataset_id, version


def rows(
    pool: ConnectionPool, tenant: str, dataset: str, *, version: int | None, limit: int, cursor: str | None
) -> bytes:
    """One page of clean rows as a JSON body, rendered by PostgreSQL (decimals keep every digit); the route sends
    these bytes as they are."""
    after = None
    if cursor is not None:
        try:
            after = decode_rows_cursor(cursor)
        except InvalidCursor as error:
            raise invalid_cursor(str(error)) from None
        _same_dataset(dataset, after.dataset)
    version = _pinned_version(version, after.version if after else None)
    if not is_dataset_name(dataset):
        raise _no_dataset(dataset) if version is None else _unknown_version(tenant, dataset, version)
    with pool.connection() as conn:
        dataset_id, version = _resolve(conn, tenant, dataset, version)
        saved = versions.get(conn, tenant, dataset_id, version)
        if saved is None:
            raise _unknown_version(tenant, dataset, version)
        page = clean.rows_page(conn, dataset_id, version, saved.columns, after, limit + 1)
    more, page = len(page) > limit, page[:limit]
    next_cursor = None
    if more:
        last = page[-1]
        next_cursor = encode_cursor(RowsCursor(dataset, version, last.source_file, last.source_row, last.raw_id))
    body = "".join(
        [
            '{"dataset":',
            json.dumps(dataset),
            ',"version":',
            str(version),
            ',"rows":[',
            ",".join(row.json for row in page),
            '],"next_cursor":',
            json.dumps(next_cursor),
            "}",
        ]
    )
    return body.encode("utf-8")


def rejected(
    pool: ConnectionPool, tenant: str, dataset: str, *, version: int, limit: int, cursor: str | None
) -> RejectedPage:
    after = None
    if cursor is not None:
        try:
            after = decode_rejected_cursor(cursor)
        except InvalidCursor as error:
            raise invalid_cursor(str(error)) from None
        _same_dataset(dataset, after.dataset)
        _pinned_version(version, after.version)
    if not is_dataset_name(dataset):
        raise _unknown_version(tenant, dataset, version)
    with pool.connection() as conn:
        dataset_id, version = _resolve(conn, tenant, dataset, version)
        page = clean.rejected_page(conn, dataset_id, version, after, limit + 1)
    more, page = len(page) > limit, page[:limit]
    next_cursor = None
    if more:
        last = page[-1]
        next_cursor = encode_cursor(
            RejectedCursor(dataset, version, last.source_file, last.source_row, last.raw_id, last.column)
        )
    return RejectedPage(
        dataset=dataset,
        version=version,
        items=[
            RejectedItem(
                source_file=item.source_file,
                source_row=item.source_row,
                column=item.column,
                value=item.value,
                reason=item.reason,
            )
            for item in page
        ],
        next_cursor=next_cursor,
    )
