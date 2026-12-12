"""The base of an activation stack is marked as such.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-12

The first activation of a dataset compares the new version with the version readers saw by default (the highest
built one) and records that version as the base of the stack, so rolling back the first activation returns readers
to it (A19). The base was never activated by a request; `base` says so, so the log stays an honest record of what
clients asked for.
"""

from __future__ import annotations

from alembic import op

revision = "0007"
down_revision: str | None = "0006"
branch_labels = None
depends_on = None

UPGRADE = [
    "ALTER TABLE activation_log ADD COLUMN base BOOLEAN NOT NULL DEFAULT false",
    "COMMENT ON COLUMN activation_log.base IS 'the version readers saw by default before the first activation'",
]

DOWNGRADE = [
    "ALTER TABLE activation_log DROP COLUMN IF EXISTS base",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
