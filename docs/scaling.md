# Scaling notes

Notes collected while building, to be written up as one page at the end. Each says what grows, how fast, and what we
would do about it.

## `check_failures` grows with every check run

Every suggestion stores the failing values of its run 1, and a successful approval adds run 2 beside it: runs are
append-only (A31), so nothing is ever replaced. A dataset with many failing values that is suggested again and again
stores them again each time. Measured: GV attendance stores 125 values per suggestion (A34); before A34 it stored
96,071, and 22 suggestions made 2.16M rows (604 MB with its primary key).

What we'd do, in order:
- **Retention per suggestion.** Keep the latest run of every suggestion and the runs of the last N days; delete the
  rest in a nightly job. A cursor names its run, so a client paging a deleted run gets a 422 `invalid_cursor` and
  starts again from the latest run.
- **Partitioning.** Partition `check_failures` by suggestion creation month, so retention drops a partition instead
  of deleting rows, and old runs never slow the primary key down.
- **The foreign key.** About half of the COPY's time is the foreign key check per row. At very large volumes a
  deferred check, or none (the suggestion row is written in the same transaction), would halve it.

## A build reads the whole dataset in one transaction

A build reads every raw row of the dataset into a temporary table of cast values, then finds rejections, loads,
indexes and analyzes, all in one transaction. Measured with `make bench` on an M2 with 16 GiB: GV attendance (250,000
rows) builds in about 2.0 s (read 0.73, reject 0.31, load 0.53, index 0.36, analyze 0.10, swap 0.02). The time is
linear in rows, so 10x the rows would take about 20 s, with the temporary table and the sort for `duplicate_id`
spilling to disk beyond `BUILD_WORK_MEM` (64 MB).

What we'd do, in order:
- **Raise `BUILD_WORK_MEM`** for large datasets, so the duplicate check's sort stays in memory. It is set per build
  transaction only (`SET LOCAL`), so it doesn't change any other connection.
- **Build in chunks of `source_file`.** Every step except `duplicate_id` works row by row, so a build could cast and
  load one file at a time, then find duplicates across the whole staging table using its index.
- **Partition `raw_records` by tenant and dataset.** A build reads one dataset's rows. With many datasets, a
  partition per dataset keeps that read from touching anyone else's pages.

## Clean tables: one pair per built version, kept forever

Every built version keeps its clean table and its `_rej` table, so they can coexist and be activated or rolled back
(decision 6). Measured: GV attendance v1 is 40 MB with its indexes (20 MB of rows); its raw rows are 15 MB of JSONB.
Ten versions of a dataset that size would hold 400 MB.

What we'd do:
- **Drop clean tables of versions that are neither active nor among the last N built**, with a nightly job under the
  dataset lock. A dropped version reads as 409 `not_built` and can be rebuilt from `raw_records` at any time, since
  the saved design is immutable.
- **Drop `_rej` tables first**: they are small, but they are only needed while someone is fixing the source.

## Builds share the database with requests

`BUILD_WORKERS` (default 2) threads build at once, each holding one connection, plus one connection for heartbeats.
A build's statements can take seconds and use `BUILD_WORK_MEM` each, while API requests are short reads. If builds
slowed requests down, we would run the worker as its own process (`app/worker.py` needs only the settings and a
connection string) against the same database, or a read replica for `/rows`, and keep `BUILD_WORKERS` low.
