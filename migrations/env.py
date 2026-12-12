"""Alembic environment. Migrations are raw SQL (op.execute); there is no SQLAlchemy model to compare against.

The URL comes from `config.attributes["database_url"]` when a caller sets it (tests, scripts), otherwise from the
app's settings, so `make migrate` uses DATABASE_URL like everything else.
"""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from app.config import get_settings
from app.db.migrations import sqlalchemy_url

config = context.config

# From the command line, log like alembic usually does. Callers inside a process that has its own logging
# (the tests) set configure_logging = False. disable_existing_loggers=False keeps other loggers working.
if config.config_file_name is not None and config.attributes.get("configure_logging", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def database_url() -> str:
    return sqlalchemy_url(config.attributes.get("database_url") or get_settings().database_url)


def run_migrations_offline() -> None:
    """`alembic upgrade head --sql`: print the SQL instead of running it."""
    context.configure(url=database_url(), literal_binds=True, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(database_url(), poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            # One transaction per migration: a failing migration leaves the database as it was before it.
            context.configure(connection=connection, transaction_per_migration=True)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
