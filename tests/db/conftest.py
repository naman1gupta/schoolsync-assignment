"""Fixtures for tests that need PostgreSQL. They run on TEST_DATABASE_URL, which they wipe."""

from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest

from scripts import testdb


@pytest.fixture(scope="session")
def db_url() -> str:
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
