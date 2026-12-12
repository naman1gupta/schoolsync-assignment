"""Reading raw_records, the loader's table. Every function takes the tenant and filters on it.

The dataset name is the client's string: it is only ever passed as a query parameter, never used as an identifier.
"""

from __future__ import annotations

import psycopg


def dataset_has_raw_rows(conn: psycopg.Connection, tenant_id: str, dataset: str) -> bool:
    """openapi.yaml: a dataset exists for a tenant when it has at least one row in raw_records."""
    row = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM raw_records WHERE tenant_id = %s AND dataset = %s)",
        (tenant_id, dataset),
    ).fetchone()
    return bool(row and row[0])
