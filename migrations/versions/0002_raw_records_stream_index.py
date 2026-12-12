"""An index that returns a dataset's raw rows already in check order, so streaming them needs no sort.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-12

The checks read a dataset's rows ordered by (source_file COLLATE "C", source_row, id) (decision 4), and so will the
builds. The loader's index, raw_records_tenant_dataset_idx, sorts source_file by the database's collation (en_US), so
it can't give that order. PostgreSQL then scans the whole table and sorts the dataset's rows. Measured on the term 1
seed (371,415 rows; EXPLAIN ANALYZE, warm cache):

    GV attendance (250,000 rows)  seq scan + 23 MB on-disk merge sort, 108 ms  ->  index scan, 86 ms
    GV students     (2,001 rows)  seq scan of the whole table, 13.4 ms         ->  index scan, 0.7 ms

With the index, the first row arrives at once, so the checks start while the rest is still being read. Without it, a
small dataset pays for the whole table, and that cost grows with every school group added.

This adds an index and nothing else: raw_records' columns stay exactly as the loader makes them (A25). A plain CREATE
INDEX takes seconds on this data, while it blocks writes to raw_records. On a large live table, build it first by hand
with CREATE INDEX CONCURRENTLY under the same name; IF NOT EXISTS then makes this migration a no-op.
"""

from __future__ import annotations

from alembic import op

revision = "0002"
down_revision: str | None = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS raw_records_stream_idx
            ON raw_records (tenant_id, dataset, (source_file COLLATE "C"), source_row, id)
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS raw_records_stream_idx")
