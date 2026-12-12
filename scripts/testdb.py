"""A database the tests may wipe: find it, guard it, reset it, migrate it, seed it.

Used by the db and api tests and by scripts/run_public_tests.py. reset() refuses any database that doesn't look
like a test database (require_test_database), so a wrong TEST_DATABASE_URL can't wipe real data.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import psycopg
from alembic import command
from psycopg.conninfo import conninfo_to_dict

from app.db.migrations import alembic_config
from scripts.dotenv_run import environment_with_dotenv

ROOT = Path(__file__).resolve().parents[1]
LOADER = ROOT / "seed" / "load_seed.py"


class NotATestDatabaseError(RuntimeError):
    """TEST_DATABASE_URL is missing, or names a database we must not wipe."""


def _identity(url: str) -> tuple[str, str, str]:
    params = conninfo_to_dict(url)
    return str(params.get("host") or "localhost"), str(params.get("port") or "5432"), str(params.get("dbname") or "")


def require_test_database(url: str, main_url: str | None) -> None:
    """Refuse a database whose name lacks "test", or that is the same database as DATABASE_URL."""
    identity = _identity(url)
    name = identity[2]
    if "test" not in name.lower():
        raise NotATestDatabaseError(f"refusing to wipe database {name!r}: a test database's name must contain 'test'")
    if main_url and _identity(main_url) == identity:
        raise NotATestDatabaseError(f"refusing to wipe database {name!r}: it is also DATABASE_URL")


def get_test_database_url() -> str:
    """TEST_DATABASE_URL from the environment (or .env), checked by require_test_database."""
    env = environment_with_dotenv(os.environ)
    url = env.get("TEST_DATABASE_URL")
    if not url:
        raise NotATestDatabaseError("set TEST_DATABASE_URL (see .env.example) to a database the tests may wipe")
    require_test_database(url, env.get("DATABASE_URL"))
    return url


def reset(url: str) -> None:
    """Drop everything: schema clean and all of schema public, raw_records included. Restores public's defaults."""
    require_test_database(url, environment_with_dotenv(os.environ).get("DATABASE_URL"))
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS clean CASCADE")
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public AUTHORIZATION pg_database_owner")
        conn.execute("GRANT USAGE ON SCHEMA public TO PUBLIC")


def migrate(url: str, revision: str = "head") -> None:
    command.upgrade(alembic_config(url), revision)


def downgrade(url: str, revision: str = "base") -> None:
    command.downgrade(alembic_config(url), revision)


def load_seed(url: str, term: int = 1, *, quiet: bool = True) -> None:
    """Run the given loader, unchanged, against `url`."""
    subprocess.run(
        [sys.executable, str(LOADER), "--term", str(term)],
        env={**os.environ, "DATABASE_URL": url},
        cwd=ROOT,
        check=True,
        stdout=subprocess.DEVNULL if quiet else None,
    )
