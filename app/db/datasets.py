"""The datasets registry, and the per-dataset lock. Every function but lock() takes the tenant and filters on it;
lock() is keyed by a dataset_id that find() already resolved under the tenant.

A dataset's surrogate id (dataset_id) names its clean tables and keys its lock; the client's dataset name is only ever
a query parameter (ADR 0001 decision 2).
"""

from __future__ import annotations

import psycopg
from psycopg.pq import TransactionStatus


def find(conn: psycopg.Connection, tenant_id: str, name: str) -> int | None:
    """The dataset's id, or None if it was never registered (no suggestion was saved for it yet)."""
    row = conn.execute(
        "SELECT dataset_id FROM datasets WHERE tenant_id = %s AND name = %s", (tenant_id, name)
    ).fetchone()
    return None if row is None else int(row[0])


def name_of(conn: psycopg.Connection, tenant_id: str, dataset_id: int) -> str | None:
    """The dataset's name, or None if this tenant has no dataset with this id."""
    row = conn.execute(
        "SELECT name FROM datasets WHERE tenant_id = %s AND dataset_id = %s", (tenant_id, dataset_id)
    ).fetchone()
    return None if row is None else str(row[0])


def get_or_create(conn: psycopg.Connection, tenant_id: str, name: str) -> int:
    """The dataset's id, registering it first if needed. Safe when two requests register the same dataset at once.

    The INSERT waits for a competing insert of the same (tenant_id, name) to finish, then does nothing. Its statement
    snapshot was taken before that row was committed, so a second statement reads it.
    """
    row = conn.execute(
        """
        INSERT INTO datasets (tenant_id, name) VALUES (%s, %s)
            ON CONFLICT (tenant_id, name) DO NOTHING
        RETURNING dataset_id
        """,
        (tenant_id, name),
    ).fetchone()
    if row is not None:
        return int(row[0])
    dataset_id = find(conn, tenant_id, name)
    if dataset_id is None:  # the row was there a moment ago, and datasets are never deleted
        raise RuntimeError(f"dataset {name!r} of {tenant_id!r} vanished while it was being registered")
    return dataset_id


def lock(conn: psycopg.Connection, dataset_id: int) -> None:
    """Take the dataset's lock until the transaction ends: the only advisory lock this service takes, keyed by
    dataset_id.

    Everything that decides what a dataset's latest version is, or which tables are live, holds it: saving a version
    (ADR 0001 decision 1, A32), and later swapping in a build and switching the active version. Inside it, "the
    latest version" can't change under the code that reads it. It must be called inside a transaction; it waits for
    the holder to finish.
    """
    if conn.autocommit and conn.info.transaction_status == TransactionStatus.IDLE:
        # In autocommit mode outside a transaction block, the lock would end with this very statement.
        raise RuntimeError("the dataset lock lasts for a transaction: call it inside one")
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (dataset_id,))
