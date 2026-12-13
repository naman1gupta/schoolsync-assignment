"""Saved versions (schema_versions). Every function takes the tenant and filters on it.

schema_versions is append-only (a trigger refuses UPDATE, DELETE and TRUNCATE). Versions are numbered 1, 2, 3 per
dataset; the caller holds the dataset lock (app.db.datasets.lock) while it reads the latest and inserts the next, so no
number is skipped or used twice (ADR 0001 decision 1, A32).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from app.domain.design import Column, column_json, columns_from_json


@dataclass(frozen=True)
class VersionRow:
    version: int
    change_type: str
    created_at: datetime


@dataclass(frozen=True)
class SavedVersion:
    version: int
    change_type: str
    columns: tuple[Column, ...]
    design_hash: str
    created_at: datetime
    changes: str | None


_SAVED = sql.SQL("SELECT version, change_type, columns, design_hash, created_at, changes FROM schema_versions")
_LATEST = sql.SQL("{saved} WHERE tenant_id = %s AND dataset_id = %s ORDER BY version DESC LIMIT 1").format(saved=_SAVED)
_ONE = sql.SQL("{saved} WHERE tenant_id = %s AND dataset_id = %s AND version = %s").format(saved=_SAVED)


def _saved(row: tuple[Any, ...]) -> SavedVersion:
    return SavedVersion(
        version=int(row[0]),
        change_type=row[1],
        columns=columns_from_json(row[2]),
        design_hash=row[3],
        created_at=row[4],
        changes=row[5],
    )


def list_versions(conn: psycopg.Connection, tenant_id: str, dataset: str) -> list[VersionRow]:
    """The dataset's saved versions, oldest first."""
    rows = conn.execute(
        """
        SELECT v.version, v.change_type, v.created_at
          FROM schema_versions v
          JOIN datasets d ON d.dataset_id = v.dataset_id AND d.tenant_id = v.tenant_id
         WHERE d.tenant_id = %s AND d.name = %s
         ORDER BY v.version
        """,
        (tenant_id, dataset),
    ).fetchall()
    return [VersionRow(version=r[0], change_type=r[1], created_at=r[2]) for r in rows]


def latest(conn: psycopg.Connection, tenant_id: str, dataset_id: int) -> SavedVersion | None:
    """The dataset's highest version, or None before its first. Read it under the dataset lock to act on it."""
    row = conn.execute(_LATEST, (tenant_id, dataset_id)).fetchone()
    return None if row is None else _saved(row)


def get(conn: psycopg.Connection, tenant_id: str, dataset_id: int, version: int) -> SavedVersion | None:
    row = conn.execute(_ONE, (tenant_id, dataset_id, version)).fetchone()
    return None if row is None else _saved(row)


def insert(
    conn: psycopg.Connection,
    tenant_id: str,
    dataset_id: int,
    *,
    version: int,
    change_type: str,
    columns: Sequence[Column],
    design_hash: str,
    changes: str,
    suggestion_id: uuid.UUID,
    approved_by: str | None,
) -> None:
    """Save a version. Its columns are kept in the suggestion's order, without confidence (A9)."""
    conn.execute(
        """
        INSERT INTO schema_versions (tenant_id, dataset_id, version, change_type, columns, design_hash, changes,
                                     suggestion_id, approved_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            tenant_id,
            dataset_id,
            version,
            change_type,
            Jsonb([column_json(column, design_only=True) for column in columns]),
            design_hash,
            changes,
            suggestion_id,
            approved_by,
        ),
    )
