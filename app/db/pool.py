"""The connection pool the API uses (psycopg 3, synchronous; route handlers run in a thread pool)."""

from __future__ import annotations

import psycopg
from psycopg_pool import ConnectionPool

from app.config import Settings


def open_pool(settings: Settings) -> ConnectionPool:
    """Open the pool and wait for its first connection, so a wrong DATABASE_URL fails at start-up, not later."""

    def configure(conn: psycopg.Connection) -> None:
        # Session settings for every connection, set with parameters like any other value.
        conn.execute("SELECT set_config('statement_timeout', %s, false)", (str(settings.statement_timeout_ms),))
        conn.execute("SELECT set_config('application_name', %s, false)", ("schoolsync-api",))
        conn.commit()

    pool = ConnectionPool(
        conninfo=settings.database_url,
        min_size=1,
        max_size=settings.db_pool_max,
        configure=configure,
        check=ConnectionPool.check_connection,
        open=False,
        name="schoolsync-api",
    )
    pool.open(wait=True, timeout=10)
    return pool
