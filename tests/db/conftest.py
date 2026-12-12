"""Fixtures for tests that need PostgreSQL. They run on TEST_DATABASE_URL, which they wipe."""

from __future__ import annotations

import threading
from collections.abc import Iterator

import psycopg
import pytest

from app.config import Settings
from app.db.pool import open_pool
from scripts import testdb
from tests.db.building import Service
from tests.logcheck import Capture


@pytest.fixture(autouse=True)
def _session_logs(session_logs: Capture) -> None:
    """Every db test runs under the session-wide log check (tests/logcheck.py)."""


@pytest.fixture(scope="session")
def db_url() -> str:
    """TEST_DATABASE_URL, once nothing else in this process runs builds on it. These tests queue jobs and run them by
    hand (tests/db/building.py); an app's build worker left running would claim them first."""
    workers = sorted(t.name for t in threading.enumerate() if t.name.startswith("build-worker"))
    if workers:
        pytest.fail(f"a build worker is still running ({', '.join(workers)}): stop its app before the db tests")
    try:
        return testdb.get_test_database_url()
    except testdb.NotATestDatabaseError as exc:
        pytest.exit(f"database tests can't run: {exc}", returncode=2)


@pytest.fixture
def empty_db(db_url: str) -> str:
    """A database with nothing in it, not even raw_records."""
    testdb.reset(db_url)
    return db_url


@pytest.fixture
def migrated_db(empty_db: str) -> str:
    testdb.migrate(empty_db)
    return empty_db


@pytest.fixture(scope="module")
def shared_migrated_db(db_url: str) -> str:
    """Migrated once per module, for tests that only read or that clean up after themselves."""
    testdb.reset(db_url)
    testdb.migrate(db_url)
    return db_url


@pytest.fixture
def conn(migrated_db: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(migrated_db, autocommit=True) as connection:
        yield connection


@pytest.fixture
def service(migrated_db: str) -> Iterator[Service]:
    """The services on a fresh database, with jobs run by the test itself (tests/db/building.py)."""
    settings = Settings(_env_file=None, database_url=migrated_db, swap_lock_timeout_ms=100, swap_retries=50)
    helper = Service(migrated_db, open_pool(settings), settings)
    try:
        yield helper
    finally:
        helper.close()


@pytest.fixture(scope="module")
def seeded(db_url: str) -> Iterator[Service]:
    """The term 1 seed, migrated and loaded once per module; the module's tests share it (tests/db/seed.py)."""
    testdb.reset(db_url)
    testdb.migrate(db_url)
    testdb.load_seed(db_url, 1)
    settings = Settings(_env_file=None, database_url=db_url)
    helper = Service(db_url, open_pool(settings), settings)
    try:
        yield helper
    finally:
        helper.close()
