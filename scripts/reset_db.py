"""make reset-db: wipe everything the service owns in DATABASE_URL, keep the raw data, and migrate back to head.

Alembic downgrades to base, then upgrades to head. Migration 0001's downgrade drops every table the service made, and
schema clean with every clean table, but never raw_records, which belongs to the loader (A25). So whichever terms are
loaded stay loaded, and the service starts again from no datasets, versions, suggestions, failures or jobs.

Stop the service first: a request that is running holds locks that the downgrade would wait for.
"""

from __future__ import annotations

import sys

import psycopg
from alembic import command
from psycopg.conninfo import conninfo_to_dict

from app.config import get_settings
from app.db.migrations import alembic_config, head_revision


def reset(url: str) -> tuple[int, int]:
    """Downgrade to base and upgrade to head; return the raw rows kept, and how many datasets they make."""
    command.downgrade(alembic_config(url), "base")
    command.upgrade(alembic_config(url), "head")
    with psycopg.connect(url) as conn:
        row = conn.execute("SELECT count(*), count(DISTINCT (tenant_id, dataset)) FROM raw_records").fetchone()
    return (int(row[0]), int(row[1])) if row is not None else (0, 0)


def main() -> int:
    url = get_settings().database_url
    name = conninfo_to_dict(url).get("dbname") or "?"  # the name only: the URL may hold a password
    rows, datasets = reset(url)
    print(
        f"reset-db: wiped everything the service owns in database {name!r} and migrated it to {head_revision()}; "
        f"kept raw_records ({rows:,} rows in {datasets} datasets)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
