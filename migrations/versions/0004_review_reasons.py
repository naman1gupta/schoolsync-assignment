"""Review reasons: why a suggestion was not approved by itself, kept on the suggestion.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-12

openapi.yaml's SuggestionResult has exactly six keys, so the API can't say why a suggestion needs a person. The
reasons (each failing check with its numbers, then each reason the change needs a person) are stored here for the
latest check run, logged with the decision, and written into the version's `changes` when a person approves.
docs/api-notes.md proposes a `review_reasons` field for the contract.

Rows from before this revision get an empty list: an internal column, never shown by the API.
"""

from __future__ import annotations

from alembic import op

revision = "0004"
down_revision: str | None = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE suggestions
            ADD COLUMN review_reasons JSONB NOT NULL DEFAULT '[]'
                CONSTRAINT suggestions_review_reasons_is_a_list CHECK (jsonb_typeof(review_reasons) = 'array')
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE suggestions DROP COLUMN IF EXISTS review_reasons")
