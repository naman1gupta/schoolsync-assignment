"""Graceful stops don't use up a build's attempts.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-12

`attempts` counts claims. It only grows, because it is the fencing token a swap checks and part of the staging table
names, so a worker that lost its claim can never act as a later attempt. `stops` counts the claims that ended with
the worker handing the job back on a graceful stop (a deploy, Ctrl-C). The worker gives a job up when
attempts - stops, the claims that ended in a crash, reaches JOB_MAX_ATTEMPTS (A38).
"""

from __future__ import annotations

from alembic import op

revision = "0006"
down_revision: str | None = "0005"
branch_labels = None
depends_on = None

UPGRADE = [
    "ALTER TABLE jobs ADD COLUMN stops INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE jobs ADD CONSTRAINT jobs_stops_within_attempts CHECK (stops >= 0 AND stops <= attempts)",
]

DOWNGRADE = [
    "ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_stops_within_attempts",
    "ALTER TABLE jobs DROP COLUMN IF EXISTS stops",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
