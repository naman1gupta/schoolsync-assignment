"""Build jobs: an order for claims, one running build per version, and per-step timings.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-12

- `seq` numbers jobs in the order they were asked for. Workers claim queued jobs in that order, and a build's staging
  tables are named from it (clean.d{dataset_id}_v{version}_b{seq}_{attempt}), so two attempts at one job never share
  a table name. A UUID can't give an order; created_at can tie.
- `jobs_one_running_build_idx` lets at most one build of a (dataset, version) run at a time. The claim query already
  skips a version that has a running build; when two workers race past that check at the same instant, this index
  makes the second claim fail and roll back, and its job stays queued. One at a time, in seq order, is what makes the
  newer of two builds the one that stays live (app/services/builds.py has the second guard, at the swap).
- `timings` holds how long each step of the build took (internal; the bench reads it).

jobs_queued_idx now follows the claim order (seq) instead of created_at.
"""

from __future__ import annotations

from alembic import op

revision = "0005"
down_revision: str | None = "0004"
branch_labels = None
depends_on = None

UPGRADE = [
    "ALTER TABLE jobs ADD COLUMN seq BIGINT GENERATED ALWAYS AS IDENTITY",
    "ALTER TABLE jobs ADD CONSTRAINT jobs_seq_key UNIQUE (seq)",
    "ALTER TABLE jobs ADD COLUMN timings JSONB",
    "DROP INDEX IF EXISTS jobs_queued_idx",
    "CREATE INDEX jobs_queued_idx ON jobs (seq) WHERE status = 'queued'",
    "CREATE UNIQUE INDEX jobs_one_running_build_idx ON jobs (dataset_id, version) WHERE status = 'running'",
]

DOWNGRADE = [
    "DROP INDEX IF EXISTS jobs_one_running_build_idx",
    "DROP INDEX IF EXISTS jobs_queued_idx",
    "CREATE INDEX jobs_queued_idx ON jobs (created_at) WHERE status = 'queued'",
    "ALTER TABLE jobs DROP COLUMN IF EXISTS timings",
    "ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_seq_key",
    "ALTER TABLE jobs DROP COLUMN IF EXISTS seq",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
