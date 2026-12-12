"""The service refuses to start on a database that isn't at the migration head (assumption A27)."""

from __future__ import annotations

import os
import subprocess
import sys

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.config import ROOT, Settings
from app.db.migrations import SchemaNotCurrentError, ensure_schema_current, head_revision
from app.main import create_app


def test_refuses_to_start_on_an_unmigrated_database(empty_db: str) -> None:
    with pytest.raises(SchemaNotCurrentError, match=r"never been migrated.*Run: make migrate"):
        ensure_schema_current(empty_db)


def test_names_both_revisions_when_the_database_is_behind(migrated_db: str) -> None:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute("UPDATE alembic_version SET version_num = '0000'")
    with pytest.raises(
        SchemaNotCurrentError, match=f"at revision 0000, but this code needs revision {head_revision()}"
    ):
        ensure_schema_current(migrated_db)


def test_python_m_app_stops_with_one_clear_line(empty_db: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "app"],
        cwd=ROOT,
        env={**os.environ, "DATABASE_URL": empty_db},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 1
    assert "Run: make migrate" in result.stderr
    assert "Traceback" not in result.stderr


def test_the_app_itself_refuses_too(empty_db: str) -> None:
    """For anyone starting uvicorn directly: the lifespan runs the same check."""
    app = create_app(Settings(_env_file=None, database_url=empty_db))
    with pytest.raises(SchemaNotCurrentError), TestClient(app):
        pass
