"""How many failing values each check found and stored, per check run.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-13

A check stores at most FAILURES_STORED_PER_CHECK failing values per run (A1), so check_failures alone can't say whether
a check's values are all there. check_failure_counts records, for every check of a run that failed at least once, how
many values failed, how many were stored, and whether the limit cut them (capped). A not_empty check on a column that
never appears stores nothing and is not capped: column_exists says why every row is empty (A34). GET .../failures
shows these counts beside the values.

Written in the transaction that writes the run's check_failures, and never changed afterwards, like them.
"""

from __future__ import annotations

from alembic import op

revision = "0007"
down_revision: str | None = "0006"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    CREATE TABLE check_failure_counts (
        tenant_id      TEXT    NOT NULL,
        suggestion_id  UUID    NOT NULL,
        run            INTEGER NOT NULL CHECK (run >= 1),
        check_index    INTEGER NOT NULL,
        check_name     TEXT    NOT NULL,
        column_name    TEXT,
        failed         BIGINT  NOT NULL CHECK (failed >= 0),
        stored         BIGINT  NOT NULL CHECK (stored >= 0 AND stored <= failed),
        capped         BOOLEAN NOT NULL,
        CONSTRAINT check_failure_counts_pkey PRIMARY KEY (suggestion_id, run, check_index),
        CONSTRAINT check_failure_counts_suggestion_fkey FOREIGN KEY (suggestion_id, tenant_id)
            REFERENCES suggestions (suggestion_id, tenant_id) ON DELETE CASCADE
    )
    """,
]

DOWNGRADE = ["DROP TABLE IF EXISTS check_failure_counts"]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
