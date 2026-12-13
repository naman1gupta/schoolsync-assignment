"""Suggestions: what was suggested, the design as it stands, and the latest check run's result. Every function takes the
tenant and filters on it.

`checks` is stored exactly as the API shows it (a list of openapi.yaml CheckResult objects), so a GET returns what the
POST returned. `run` is the latest check run: 1 when suggested, 2 once a person's approval succeeds (migration 0003).
`review_reasons` is internal: why that run's result was not approved by itself, or, after an approval, what the person
accepted (migration 0004).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from app.domain.design import Column, column_json, columns_from_json


@dataclass(frozen=True)
class SuggestionRecord:
    suggestion_id: uuid.UUID
    dataset_id: int
    dataset: str
    decision: str
    columns: tuple[Column, ...]
    checks: list[dict[str, Any]]
    version: int | None
    change_type: str | None
    run: int


_SELECT = sql.SQL(
    """
    SELECT s.suggestion_id, s.dataset_id, d.name, s.decision, s.columns, s.result, s.version, s.change_type, s.run
      FROM suggestions s
      JOIN datasets d ON d.dataset_id = s.dataset_id AND d.tenant_id = s.tenant_id
     WHERE s.tenant_id = %s AND s.suggestion_id = %s
    """
)
_SELECT_FOR_UPDATE = sql.SQL("{select} FOR UPDATE OF s").format(select=_SELECT)


def _record(row: tuple[Any, ...]) -> SuggestionRecord:
    return SuggestionRecord(
        suggestion_id=row[0],
        dataset_id=int(row[1]),
        dataset=row[2],
        decision=row[3],
        columns=columns_from_json(row[4]),
        checks=row[5],
        version=row[6],
        change_type=row[7],
        run=int(row[8]),
    )


def get(conn: psycopg.Connection, tenant_id: str, suggestion_id: uuid.UUID) -> SuggestionRecord | None:
    row = conn.execute(_SELECT, (tenant_id, suggestion_id)).fetchone()
    return None if row is None else _record(row)


def get_for_update(conn: psycopg.Connection, tenant_id: str, suggestion_id: uuid.UUID) -> SuggestionRecord | None:
    """The suggestion, with its row locked until the transaction ends, so no other approval can change it meanwhile."""
    row = conn.execute(_SELECT_FOR_UPDATE, (tenant_id, suggestion_id)).fetchone()
    return None if row is None else _record(row)


def insert(
    conn: psycopg.Connection,
    tenant_id: str,
    dataset_id: int,
    *,
    decision: str,
    columns: Sequence[Column],
    checks: list[dict[str, Any]],
    change_type: str | None,
    review_reasons: Sequence[str],
) -> uuid.UUID:
    """Record a new suggestion as run 1. Its version is set afterwards by set_version, once that version exists."""
    design = Jsonb([column_json(column) for column in columns])
    row = conn.execute(
        """
        INSERT INTO suggestions (tenant_id, dataset_id, decision, suggested_columns, columns, result, change_type,
                                 review_reasons, run, approved_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 1, CASE WHEN %s = 'approved' THEN now() END)
        RETURNING suggestion_id
        """,
        (
            tenant_id,
            dataset_id,
            decision,
            design,
            design,
            Jsonb(checks),
            change_type,
            Jsonb(list(review_reasons)),
            decision,
        ),
    ).fetchone()
    if row is None:  # INSERT ... RETURNING returns the row it inserted, or raises
        raise RuntimeError("INSERT INTO suggestions returned no row")
    return uuid.UUID(str(row[0]))


def set_version(conn: psycopg.Connection, tenant_id: str, suggestion_id: uuid.UUID, version: int) -> None:
    """Point an approved suggestion at its version. The version row refers back to the suggestion, so the suggestion is
    inserted first and pointed at its version once that exists."""
    conn.execute(
        "UPDATE suggestions SET version = %s, updated_at = now() WHERE tenant_id = %s AND suggestion_id = %s",
        (version, tenant_id, suggestion_id),
    )


def mark_approved(
    conn: psycopg.Connection,
    tenant_id: str,
    suggestion_id: uuid.UUID,
    *,
    run: int,
    columns: Sequence[Column],
    checks: list[dict[str, Any]],
    change_type: str | None,
    version: int,
    approved_by: str | None,
    accepted: Sequence[str],
) -> None:
    """A person's approval succeeded: the merged design, the new run's result, what the person accepted, and the
    version it saved."""
    conn.execute(
        """
        UPDATE suggestions
           SET decision = 'approved', columns = %s, result = %s, change_type = %s, version = %s, run = %s,
               review_reasons = %s, approved_by = %s, approved_at = now(), updated_at = now()
         WHERE tenant_id = %s AND suggestion_id = %s
        """,
        (
            Jsonb([column_json(column) for column in columns]),
            Jsonb(checks),
            change_type,
            version,
            run,
            Jsonb(list(accepted)),
            approved_by,
            tenant_id,
            suggestion_id,
        ),
    )
