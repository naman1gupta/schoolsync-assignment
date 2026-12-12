"""Saved versions (schema_versions) and the datasets registry. Every function takes the tenant and filters on it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import psycopg


@dataclass(frozen=True)
class VersionRow:
    version: int
    change_type: str
    created_at: datetime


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
