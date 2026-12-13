"""Helpers for build tests: save versions through the services, then run jobs one at a time on a connection the test
holds, so a test decides exactly when each job is claimed and run (no worker threads unless the test starts one)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.config import Settings
from app.db import jobs
from app.db.jobs import Claim
from app.domain.design import parse_approval, parse_suggestion
from app.services import builds, rows, suggestions

GV = "green_valley"
SR = "sunrise"

RawRow = dict[str, Any] | tuple[str, int, dict[str, Any]]


def column(
    source: str, meaning: str, typ: str = "text", empty: bool = False, pid: bool = False, **extra: Any
) -> dict[str, Any]:
    return {"source_name": source, "meaning": meaning, "type": typ, "can_be_empty": empty, "part_of_id": pid, **extra}


@dataclass
class Service:
    url: str
    pool: ConnectionPool
    settings: Settings
    _conn: psycopg.Connection | None = field(default=None, repr=False)

    # -- data and versions ---------------------------------------------------------------------------------------

    def add_rows(self, dataset: str, rows_: Sequence[RawRow], tenant: str = GV) -> list[int]:
        """Insert raw rows (dicts: test.csv, numbered from 1; or (source_file, source_row, dict)). Returns their ids."""
        ids = []
        with psycopg.connect(self.url, autocommit=True) as conn:
            for number, row in enumerate(rows_, 1):
                source_file, source_row, values = row if isinstance(row, tuple) else ("test.csv", number, row)
                inserted = conn.execute(
                    "INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)"
                    " VALUES (%s, %s, %s, %s, %s) RETURNING id",
                    (tenant, dataset, source_file, source_row, Jsonb(values)),
                ).fetchone()
                assert inserted is not None
                ids.append(int(inserted[0]))
        return ids

    def save_version(
        self,
        dataset: str,
        columns: list[dict[str, Any]],
        tenant: str = GV,
        overrides: list[dict[str, Any]] | None = None,
    ) -> int:
        """Suggest, approve if a person is needed, and return the saved version."""
        suggestion = parse_suggestion(json.loads(json.dumps({"dataset": dataset, "columns": columns})), tenant)
        result = suggestions.create(self.pool, tenant, suggestion)
        if result.decision != "approved":
            approval = {"approved_by": "tests", "columns": overrides or []}
            result = suggestions.approve(self.pool, tenant, result.suggestion_id, parse_approval(approval))
        assert result.decision == "approved", result
        assert result.version is not None
        return result.version

    # -- jobs ----------------------------------------------------------------------------------------------------

    @property
    def conn(self) -> psycopg.Connection:
        """The connection this test's "worker" runs jobs on (autocommit, like the real worker's)."""
        if self._conn is None or self._conn.closed:
            self._conn = psycopg.connect(self.url, autocommit=True)
        return self._conn

    def queue(self, dataset: str, version: int, tenant: str = GV) -> str:
        return builds.start(self.pool, tenant, dataset, version).job_id

    def claim(self, conn: psycopg.Connection | None = None) -> Claim | None:
        return jobs.claim(
            conn or self.conn,
            stale_after_s=self.settings.job_stale_after_s,
            max_attempts=self.settings.job_max_attempts,
        )

    def run_next(self) -> Claim:
        claim = self.claim()
        assert claim is not None, "no job to run"
        builds.run_build(self.conn, claim, self.settings)
        return claim

    def job(self, job_id: str, tenant: str = GV) -> dict[str, Any]:
        return builds.get_job(self.pool, tenant, job_id).model_dump()

    def build(self, dataset: str, version: int, tenant: str = GV) -> dict[str, Any]:
        """Queue a build, run it here, and return the job as GET /jobs shows it."""
        job_id = self.queue(dataset, version, tenant)
        claim = self.run_next()
        assert str(claim.job_id) == job_id
        return self.job(job_id, tenant)

    # -- reading -------------------------------------------------------------------------------------------------

    def rows_page(
        self, dataset: str, version: int | None = None, limit: int = 1000, cursor: str | None = None, tenant: str = GV
    ) -> dict[str, Any]:
        page: dict[str, Any] = json.loads(
            rows.rows(self.pool, tenant, dataset, version=version, limit=limit, cursor=cursor)
        )
        return page

    def all_rows(self, dataset: str, version: int | None = None, limit: int = 1000, tenant: str = GV) -> Iterator[dict]:
        cursor = None
        while True:
            page = self.rows_page(dataset, version, limit, cursor, tenant)
            yield from page["rows"]
            cursor = page["next_cursor"]
            if cursor is None:
                return

    def all_rejected(self, dataset: str, version: int, limit: int = 1000, tenant: str = GV) -> list[dict[str, Any]]:
        items, cursor = [], None
        while True:
            page = rows.rejected(self.pool, tenant, dataset, version=version, limit=limit, cursor=cursor)
            items += [item.model_dump() for item in page.items]
            cursor = page.next_cursor
            if cursor is None:
                return items

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
        self.pool.close()


def wait_for(condition: Callable[[], bool], what: str, timeout_s: float = 30) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.02)
