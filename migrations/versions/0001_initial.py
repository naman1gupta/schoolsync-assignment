"""Initial schema: raw_records (as the loader makes it), registries, versions, check failures, jobs, activation.

Revision ID: 0001
Revises:
Create Date: 2026-12-12

raw_records is created exactly as seed/load_seed.py creates it, all IF NOT EXISTS, so the loader and this migration
can run in either order (assumption A25). Everything else belongs to the service.

Every table that hangs off a dataset carries tenant_id and a foreign key on (dataset_id, tenant_id), so the database
itself guarantees a row's school group is its dataset's school group.

Raw SQL only, one statement per op.execute. Never use % or :name in this SQL: SQLAlchemy would read them as
placeholders. That is why the date function uses mod() and the trigger builds its message with ||.
"""

from __future__ import annotations

from alembic import op

revision = "0001"
down_revision: str | None = None
branch_labels = None
depends_on = None

UPGRADE = [
    # -- raw_records: identical to seed/load_seed.py's DDL (same types, defaults and index name). The loader owns
    # this table and its shape is fixed, so never change it here.
    """
    CREATE TABLE IF NOT EXISTS raw_records (
        id           BIGSERIAL PRIMARY KEY,
        tenant_id    TEXT        NOT NULL,
        dataset      TEXT        NOT NULL,
        source_file  TEXT        NOT NULL,
        source_row   INTEGER     NOT NULL,
        row_data     JSONB       NOT NULL,
        received_at  TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS raw_records_tenant_dataset_idx
        ON raw_records (tenant_id, dataset, source_file, source_row)
    """,
    # -- datasets: one row per (school group, dataset name). Clean tables are named from dataset_id, never from
    # the client's dataset name.
    """
    CREATE TABLE datasets (
        dataset_id  BIGINT      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        tenant_id   TEXT        NOT NULL,
        name        TEXT        NOT NULL,
        created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT datasets_tenant_name_key UNIQUE (tenant_id, name),
        CONSTRAINT datasets_id_tenant_key UNIQUE (dataset_id, tenant_id)
    )
    """,
    # -- suggestions: what the AI suggested, the design as it stands after approvals, and the latest result.
    """
    CREATE TABLE suggestions (
        suggestion_id      UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id          TEXT        NOT NULL,
        dataset_id         BIGINT      NOT NULL,
        decision           TEXT        NOT NULL CHECK (decision IN ('approved', 'needs_review', 'rejected')),
        suggested_columns  JSONB       NOT NULL,
        columns            JSONB       NOT NULL,
        result             JSONB       NOT NULL,
        version            INTEGER,
        approved_by        TEXT,
        approved_at        TIMESTAMPTZ,
        created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT suggestions_id_tenant_key UNIQUE (suggestion_id, tenant_id),
        CONSTRAINT suggestions_dataset_fkey FOREIGN KEY (dataset_id, tenant_id)
            REFERENCES datasets (dataset_id, tenant_id)
    )
    """,
    # -- schema_versions: numbered 1, 2, 3 per dataset and never changed (brief rule 7). columns are kept in the
    # order of the suggestion that created the version, without confidence (assumption A9).
    """
    CREATE TABLE schema_versions (
        tenant_id      TEXT        NOT NULL,
        dataset_id     BIGINT      NOT NULL,
        version        INTEGER     NOT NULL CHECK (version >= 1),
        change_type    TEXT        NOT NULL CHECK (change_type IN ('first_version', 'column_added', 'column_removed',
                                                                   'column_renamed', 'type_widened', 'other')),
        columns        JSONB       NOT NULL,
        design_hash    TEXT        NOT NULL,
        suggestion_id  UUID,
        approved_by    TEXT,
        created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT schema_versions_pkey PRIMARY KEY (dataset_id, version),
        CONSTRAINT schema_versions_dataset_fkey FOREIGN KEY (dataset_id, tenant_id)
            REFERENCES datasets (dataset_id, tenant_id),
        CONSTRAINT schema_versions_suggestion_fkey FOREIGN KEY (suggestion_id, tenant_id)
            REFERENCES suggestions (suggestion_id, tenant_id)
    )
    """,
    """
    ALTER TABLE suggestions ADD CONSTRAINT suggestions_version_fkey
        FOREIGN KEY (dataset_id, version) REFERENCES schema_versions (dataset_id, version)
    """,
    """
    CREATE FUNCTION forbid_schema_version_changes() RETURNS trigger
        LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION USING
            ERRCODE = 'restrict_violation',
            MESSAGE = 'schema_versions is append-only: ' || TG_OP || ' is not allowed',
            HINT = 'Save a new version instead of changing or deleting an old one.';
    END;
    $$
    """,
    """
    CREATE TRIGGER schema_versions_no_update_or_delete
        BEFORE UPDATE OR DELETE ON schema_versions
        FOR EACH ROW EXECUTE FUNCTION forbid_schema_version_changes()
    """,
    """
    CREATE TRIGGER schema_versions_no_truncate
        BEFORE TRUNCATE ON schema_versions
        FOR EACH STATEMENT EXECUTE FUNCTION forbid_schema_version_changes()
    """,
    # -- check_failures: every failing value of every check, stored when the checks run (decision 15, A1).
    # The primary key is also the order of GET .../failures.
    """
    CREATE TABLE check_failures (
        tenant_id      TEXT    NOT NULL,
        suggestion_id  UUID    NOT NULL,
        check_index    INTEGER NOT NULL,
        check_name     TEXT    NOT NULL,
        column_name    TEXT,
        source_file    TEXT    COLLATE "C" NOT NULL,
        source_row     INTEGER NOT NULL,
        raw_id         BIGINT  NOT NULL,
        value          TEXT,
        CONSTRAINT check_failures_pkey PRIMARY KEY (suggestion_id, check_index, source_file, source_row, raw_id),
        CONSTRAINT check_failures_suggestion_fkey FOREIGN KEY (suggestion_id, tenant_id)
            REFERENCES suggestions (suggestion_id, tenant_id) ON DELETE CASCADE
    )
    """,
    # -- jobs: builds run by the worker threads, which claim queued jobs with FOR UPDATE SKIP LOCKED.
    """
    CREATE TABLE jobs (
        job_id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id      TEXT        NOT NULL,
        dataset_id     BIGINT      NOT NULL,
        version        INTEGER     NOT NULL,
        kind           TEXT        NOT NULL DEFAULT 'build' CHECK (kind IN ('build')),
        status         TEXT        NOT NULL DEFAULT 'queued'
                                   CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
        rows_received  BIGINT,
        rows_loaded    BIGINT,
        rows_rejected  BIGINT,
        error          TEXT,
        attempts       INTEGER     NOT NULL DEFAULT 0,
        created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
        started_at     TIMESTAMPTZ,
        heartbeat_at   TIMESTAMPTZ,
        finished_at    TIMESTAMPTZ,
        CONSTRAINT jobs_dataset_fkey FOREIGN KEY (dataset_id, tenant_id) REFERENCES datasets (dataset_id, tenant_id),
        CONSTRAINT jobs_version_fkey FOREIGN KEY (dataset_id, version)
            REFERENCES schema_versions (dataset_id, version)
    )
    """,
    # The worker's claim query only ever looks at queued jobs, oldest first.
    "CREATE INDEX jobs_queued_idx ON jobs (created_at) WHERE status = 'queued'",
    # -- clean_tables: one row per built version. Its tables are clean.d{dataset_id}_v{version} and ..._rej.
    # raw_count and raw_max_id are the raw fingerprint: activation reuses a build only while they still match
    # (assumption A18).
    """
    CREATE TABLE clean_tables (
        tenant_id      TEXT        NOT NULL,
        dataset_id     BIGINT      NOT NULL,
        version        INTEGER     NOT NULL,
        job_id         UUID        NOT NULL REFERENCES jobs (job_id),
        rows_received  BIGINT      NOT NULL,
        rows_loaded    BIGINT      NOT NULL,
        rows_rejected  BIGINT      NOT NULL,
        raw_count      BIGINT      NOT NULL,
        raw_max_id     BIGINT,
        built_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT clean_tables_pkey PRIMARY KEY (dataset_id, version),
        CONSTRAINT clean_tables_dataset_fkey FOREIGN KEY (dataset_id, tenant_id)
            REFERENCES datasets (dataset_id, tenant_id),
        CONSTRAINT clean_tables_version_fkey FOREIGN KEY (dataset_id, version)
            REFERENCES schema_versions (dataset_id, version),
        CONSTRAINT clean_tables_every_row_counted CHECK (rows_received = rows_loaded + rows_rejected)
    )
    """,
    # -- active_versions: the version readers see by default (bonus). Only a built version can be active.
    """
    CREATE TABLE active_versions (
        tenant_id     TEXT        NOT NULL,
        dataset_id    BIGINT      PRIMARY KEY,
        version       INTEGER     NOT NULL,
        activated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT active_versions_dataset_fkey FOREIGN KEY (dataset_id, tenant_id)
            REFERENCES datasets (dataset_id, tenant_id),
        CONSTRAINT active_versions_built_fkey FOREIGN KEY (dataset_id, version)
            REFERENCES clean_tables (dataset_id, version)
    )
    """,
    # -- activation_log: a stack per dataset. Activate pushes; rollback pops by setting rolled_back_at (A19).
    """
    CREATE TABLE activation_log (
        id              BIGINT      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        tenant_id       TEXT        NOT NULL,
        dataset_id      BIGINT      NOT NULL,
        version         INTEGER     NOT NULL,
        activated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
        rolled_back_at  TIMESTAMPTZ,
        CONSTRAINT activation_log_dataset_fkey FOREIGN KEY (dataset_id, tenant_id)
            REFERENCES datasets (dataset_id, tenant_id),
        CONSTRAINT activation_log_version_fkey FOREIGN KEY (dataset_id, version)
            REFERENCES schema_versions (dataset_id, version)
    )
    """,
    "CREATE INDEX activation_log_stack_idx ON activation_log (dataset_id, id) WHERE rolled_back_at IS NULL",
    # -- schema clean: the per-version tables live here. They are data that builds create, not schema
    # (assumption A26).
    "CREATE SCHEMA clean",
    """
    COMMENT ON SCHEMA clean IS
        'Clean tables made by builds: d{dataset_id}_v{version} (rows) and ..._rej (rejected values)'
    """,
    # -- make_date_or_null: make_date that returns NULL instead of raising for a day that doesn't exist (31/02,
    # 29/02/2025, year 0), so nothing can raise inside a build's INSERT ... SELECT (decision 7). A plain SQL
    # function without STRICT, so the planner can inline it; NULL in gives NULL out anyway.
    """
    CREATE FUNCTION make_date_or_null(y integer, m integer, d integer) RETURNS date
        LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
        SELECT CASE
            WHEN y BETWEEN 1 AND 9999
             AND m BETWEEN 1 AND 12
             AND d BETWEEN 1 AND CASE
                     WHEN m = 2 THEN 28 + (mod(y, 4) = 0 AND (mod(y, 100) <> 0 OR mod(y, 400) = 0))::integer
                     WHEN m IN (4, 6, 9, 11) THEN 30
                     ELSE 31
                 END
            THEN make_date(y, m, d)
        END
    $$
    """,
]

DOWNGRADE = [
    # Clean tables are derived data: everything in schema clean can be rebuilt from raw_records and the versions.
    "DROP SCHEMA IF EXISTS clean CASCADE",
    "DROP FUNCTION IF EXISTS make_date_or_null(integer, integer, integer)",
    "DROP TABLE IF EXISTS activation_log",
    "DROP TABLE IF EXISTS active_versions",
    "DROP TABLE IF EXISTS clean_tables",
    "DROP TABLE IF EXISTS jobs",
    "DROP TABLE IF EXISTS check_failures",
    "ALTER TABLE IF EXISTS suggestions DROP CONSTRAINT IF EXISTS suggestions_version_fkey",
    "DROP TABLE IF EXISTS schema_versions",  # DROP TABLE does not fire the append-only triggers
    "DROP FUNCTION IF EXISTS forbid_schema_version_changes()",
    "DROP TABLE IF EXISTS suggestions",
    "DROP TABLE IF EXISTS datasets",
    # raw_records is deliberately NOT dropped: it holds the schools' raw data and belongs to the loader
    # (seed/load_seed.py), which creates it exactly as upgrade() does (assumption A25).
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
