"""Check runs: every time a suggestion's checks run and are kept, the run gets a number, and its failures keep theirs.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-12

- suggestions.run is the suggestion's latest run: 1 when it is suggested, 2 when a person's approval succeeds. An
  approval refused with a 409 saves nothing, so it makes no run.
- check_failures.run says which run a failing value belongs to. Runs are append-only: a later run adds its failures
  and never replaces an earlier run's, so a /failures cursor that pins run 1 still pages run 1 after an approval.
- suggestions.change_type is the change from the latest version, as the suggestion's result reports it (null when the
  design is identical to it).
- schema_versions.changes says in words what the version changed, as it was worked out when the version was saved.

No code wrote suggestions or check_failures before this revision. Any rows found are run 1, which is what the
defaults below make them.
"""

from __future__ import annotations

from alembic import op

revision = "0003"
down_revision: str | None = "0002"
branch_labels = None
depends_on = None

UPGRADE = [
    "ALTER TABLE suggestions ADD COLUMN run INTEGER NOT NULL DEFAULT 1"
    " CONSTRAINT suggestions_run_check CHECK (run >= 1)",
    """
    ALTER TABLE suggestions ADD COLUMN change_type TEXT CONSTRAINT suggestions_change_type_check
        CHECK (change_type IN ('first_version', 'column_added', 'column_removed', 'column_renamed', 'type_widened',
                               'other'))
    """,
    # A writer must say which run its failures belong to, so the default only fills rows that already exist.
    "ALTER TABLE check_failures ADD COLUMN run INTEGER NOT NULL DEFAULT 1 CONSTRAINT check_failures_run_check"
    " CHECK (run >= 1)",
    "ALTER TABLE check_failures ALTER COLUMN run DROP DEFAULT",
    # The primary key is also the order of GET .../failures within a run.
    "ALTER TABLE check_failures DROP CONSTRAINT check_failures_pkey",
    """
    ALTER TABLE check_failures ADD CONSTRAINT check_failures_pkey
        PRIMARY KEY (suggestion_id, run, check_index, source_file, source_row, raw_id)
    """,
    # Adding a column is DDL: it fires none of schema_versions' append-only row triggers, and changes no saved row.
    "ALTER TABLE schema_versions ADD COLUMN changes TEXT",
]

DOWNGRADE = [
    "ALTER TABLE schema_versions DROP COLUMN IF EXISTS changes",
    # Revision 0002 kept one set of failures per suggestion: keep each suggestion's latest run.
    """
    DELETE FROM check_failures f
     USING suggestions s
     WHERE s.suggestion_id = f.suggestion_id AND f.run <> s.run
    """,
    "ALTER TABLE check_failures DROP CONSTRAINT check_failures_pkey",
    "ALTER TABLE check_failures DROP COLUMN run",
    """
    ALTER TABLE check_failures ADD CONSTRAINT check_failures_pkey
        PRIMARY KEY (suggestion_id, check_index, source_file, source_row, raw_id)
    """,
    "ALTER TABLE suggestions DROP COLUMN change_type",
    "ALTER TABLE suggestions DROP COLUMN run",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
