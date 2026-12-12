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

## What the check pass holds in memory

The checks run in one pass over the streamed raw rows (`app/domain/checks.py`). Most of what they keep is bounded:
counters, and up to 10 sample rows per check. Two structures grow with the data, and the service keeps one list on
top of them. Measured with tracemalloc, each against the same run without it:

| What | Holds | Worst case | 250,000 rows | 2.5M rows (10x) |
| --- | --- | --- | --- | --- |
| `id_unique` key set (`_IdChecks.seen`) | every full ID seen so far | one ID per row, always (it is needed whether the check passes or not) | 44 MiB for GV attendance's real (Roll_No, Date) IDs, 183 bytes a row | about 440 MiB |
| `date_ambiguous` buffer (`_HeldTally.held`) | each ambiguous date, until a date that reads only one way settles the day/month order (A34) | one value per row, when every date is ambiguous | 76 MiB, 320 bytes a value | 765 MiB (measured) |
| the service's failure list (`run_checks_on_rows`) | every failing value of every check, until the save transaction COPYs them | one per check per row | 320 bytes a value | |

The `date_ambiguous` buffer in practice:
- Each held value is a `Failure` with its `RowRef`, the row's own copy of the file name, and the raw value: about
  320 bytes. The worst case was measured on synthetic rows shaped like the seed (a new string per row for the file
  name and the value, as psycopg returns them).
- On the term 1 seed it never holds much. In every column whose check passes, a date settled the order by the third
  value (at most 2 held). In the one column whose check fails, Sunrise exam_marks `Exam_Date`, it holds all 8,640
  values (about 2.6 MiB), and those are stored anyway.
- When the check fails, the held values go into the service's failure list: the same objects, not copies. So the
  buffer then adds almost nothing (78 MiB with the list against 76 MiB without, at 250,000 rows). It costs extra
  memory only while it holds dates that a later date then makes harmless: at most one per row read before that date.

What we'd do at 10x, in order:
- **Share the file name.** Every held value, failure and sample keeps its own copy of `source_file` (about 75 of
  the 320 bytes). One dict in `stream_rows`, mapping each name to a single string, cuts the buffer and the failure
  list by about a quarter, and changes nothing else.
- **Spill the buffer and the failure list to disk.** Write them to a `tempfile.SpooledTemporaryFile` in COPY's text
  format: in memory up to a cap (say 32 MB), on disk beyond it. The save transaction COPYs straight from the file.
  The date buffer gets a spool of its own: discarded when a date settles the order, appended to the main one when the
  check fails. `app/domain` stays pure: the service passes in the sink and a factory for holders.
- **Or a temp table, with care.** The check pass runs in a read-only transaction, which takes no lock and writes
  nothing, and PostgreSQL refuses `CREATE TABLE` there, even for a temporary table (tested). A temp table created
  before that transaction does work: a read-only transaction may write to temporary tables (tested). But a temp
  table belongs to one connection, and today the pass and the save transaction take separate connections from the
  pool, so the service would have to hold one connection for both. The spooled file avoids that.
- **For `id_unique`:** keep a 16-byte digest of each ID instead of its strings (83 bytes a row; a collision could
  hide a repeat, at odds near 1 in 10^26 for 2.5 million IDs), or count the repeats in SQL with `row_number()` over
  the ID, which spills to disk instead of filling memory. The build's `duplicate_id` already works that way.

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

## Join checks count values, never join rows

A join check groups each side by the column's value and joins only the two aggregates (A41), in one statement. Its
cost is one scan and one aggregate per side: linear in the two tables' rows, whatever the join's shape. Measured on
the dev database (median of 5):
- GV attendance (249,875 rows) to students (2,001): 31 ms.
- GV attendance to itself: 46 ms. Joining the rows instead would produce 31,218,887 rows (2,000 students, about 125
  rows each, squared), and a many-to-many join of a 10x table would produce 100x that.
- GV exam_marks (20,000) to students: 16 ms.

At 10x the rows the check stays a pair of scans, so about 0.3 to 0.5 s (extrapolated from these numbers, not
measured). What we'd add, if checks became frequent:
- **An index on each join column** (`CREATE INDEX ... ON clean.d{id}_v{n} (student_id)`, made by the build for
  columns that are often joined), so the aggregates become index-only scans.
- **Cache the per-value counts per built version.** A clean table never changes after its swap, so the aggregate
  of a (version, column) can be kept until the next build of that version replaces it.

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
