"""Where the database schema stands: the Alembic config, the migration head, and the start-up check.

The service refuses to start on a database that is not at the head revision (assumption A27): code running on an
old schema fails later, in confusing ways.
"""

from __future__ import annotations

from pathlib import Path

import psycopg
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = ROOT / "alembic.ini"


class SchemaNotCurrentError(RuntimeError):
    """The database is not at the migration head this code expects."""


def sqlalchemy_url(url: str) -> str:
    """Alembic runs on SQLAlchemy, which must be told to use psycopg 3: postgresql+psycopg://..."""
    parsed = make_url(url)
    if parsed.drivername in ("postgresql", "postgres"):
        parsed = parsed.set(drivername="postgresql+psycopg")
    return parsed.render_as_string(hide_password=False)


def alembic_config(database_url: str | None = None) -> Config:
    """The Alembic config. With a URL (tests, scripts), migrate that database and leave logging alone."""
    config = Config(str(ALEMBIC_INI))
    if database_url is not None:
        config.attributes["database_url"] = database_url
        config.attributes["configure_logging"] = False
    return config


def head_revision() -> str:
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    if head is None:
        raise RuntimeError("no migrations found in migrations/versions")
    return head


def current_revision(conn: psycopg.Connection) -> str | None:
    """The revision the database is at, or None if it was never migrated."""
    row = conn.execute("SELECT to_regclass('public.alembic_version') IS NOT NULL").fetchone()
    if row is None or not row[0]:
        return None
    version = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    return None if version is None else str(version[0])


def ensure_schema_current(conninfo: str) -> None:
    """Raise SchemaNotCurrentError, with what to do about it, unless the database is at the head revision."""
    with psycopg.connect(conninfo, connect_timeout=10) as conn:
        current = current_revision(conn)
    head = head_revision()
    if current != head:
        found = "has never been migrated" if current is None else f"is at revision {current}"
        raise SchemaNotCurrentError(f"the database {found}, but this code needs revision {head}. Run: make migrate")
