# Scaling: 50 school groups, files 10x bigger

What breaks first, measured, and what we would change, in order. The service as built is sized for the brief: two
groups, 470,000 raw rows, one process.

## How it was measured

On an Apple M2 (8 cores, 16 GiB), PostgreSQL 16 with its default `shared_buffers` (128 MB), the service started by
`python -m app`. The 10x dataset is GV attendance copied ten times into one dataset (2.5 million rows; each copy gets
its own file names and a digit in front of Roll_No, so IDs stay unique), inserted in file order as the loader writes
it. The query is at the end. Timings come from the service's own logs (`fetch_ms`, `checks_ms`, `save_ms` on
"suggestion checked"; the job's `timings`) and the process's resident memory, sampled every 0.1 s.

| Operation | 1x: GV attendance, 250,000 rows | 10x: 2,500,000 rows |
| --- | --- | --- |
| `POST /suggestions` (every check, every row) | 1.6 s: read 0.66, checks 0.96 | **22 to 30 s**: read 11.7 to 18.8, checks 10.4 to 10.9 |
| API process memory during the check pass | about +65 MB (81 MB to 147 MB) | **about +520 MB** (83 MB to 601 MB) |
| Build, as the job measures it | 2.2 s (median of 5, `RUNS=5`) | 25 to 29 s: read 7.6, reject 3.8, load 8.7, index 8.4 |
| Join check, the dataset with itself on student_id | 46 ms | 0.37 to 0.43 s |
| `GET /rows`, a page of 1,000 | 10 to 42 ms | 5 to 24 ms |

Two runs at 10x. The slower read (18.8 s) was the first, when the 10x rows sat interleaved with other rows on disk;
reloaded in file order it took 11.7 s. Reading raw rows grows faster than linearly once `raw_records` (1.4 GB here)
no longer fits in memory, and how a dataset's rows lie on disk matters.

At 50 groups the size is roughly: 50 groups x about 185,000 raw rows each today x 10 = 93 million raw rows, about
45 GB of `raw_records` (about 500 bytes a row with its indexes, measured), and about 15 GB for one built version of every
dataset (GV attendance's clean table is about 160 bytes a row with its indexes).

## What breaks first

1. **The check pass, inside the request.** At 10x one suggestion holds an HTTP request for 22 to 30 s, past many
   proxies' 30 s timeout, and grows the API process by about 520 MB. Most of that is the `id_unique` key set (440 MiB
   estimated with tracemalloc, see below). Three large suggestions at once would take 1.5 GB in the API process.
2. **Reading raw rows once they outgrow memory.** The read is half the check pass and a quarter of the build, and it
   is the part that grew faster than the row count (0.66 s to 11.7 to 18.8 s).
3. **The queue at the start of a term.** Builds stay inside the brief's 60 s even at 10x (25 to 29 s), but two worker
   threads take jobs first come, first served. If all 50 groups uploaded at once, 200 builds would queue (about
   35 s of building per group at 10x, mostly attendance), and the last group would wait about 15 minutes, even for a
   40-row table.
4. **Storage that only grows.** Every built version keeps its clean tables, and every check run keeps its failing
   values. Nothing is ever deleted.

Join checks and paged reads are not a concern: they stay well under a second at 10x.

## What we would change, in order

### 1. Take the check pass out of the request, and bound its memory

- **Run large check passes as jobs.** Above a stated size, `POST /suggestions` answers 202 with a job that ends with
  the `SuggestionResult` (proposed in `docs/api-notes.md` section 17; it changes the contract). The memory then sits
  in the worker, which runs a bounded number of them.
- **Hash the IDs.** Keep a 16-byte digest of each full ID instead of its strings: 440 MiB becomes about 200 MiB at
  2.5 million rows. A collision could hide a repeat, at odds near 1 in 10^26. Or count repeats in SQL with
  `row_number()` over the ID, as the build's `duplicate_id` already does, which spills to disk instead of memory.
- **Failures are already bounded.** Each check keeps at most `FAILURES_STORED_PER_CHECK` values (default 10,000,
  about 3 MiB at 320 bytes a value), the `date_ambiguous` buffer included, and a column that no row has keeps no
  `not_empty` values (A1, A34). Measured on GV attendance with 15 required columns no row has: 3.75 million
  `not_empty` failures counted, none held.

What the check pass holds today, measured with tracemalloc against the same run without each structure:

| What | Holds | Worst case | 250,000 rows | 2.5 million rows |
| --- | --- | --- | --- | --- |
| `id_unique` key set (`_IdChecks.seen`) | every full ID seen so far | one per row, always | 44 MiB (183 bytes a row) | about 440 MiB |
| `date_ambiguous` buffer (`_Tally.held`) | ambiguous dates, until a date that reads one way only settles the order (A34) | `FAILURES_STORED_PER_CHECK` | at most 3 MiB | at most 3 MiB |
| the failure list (`run_checks_on_rows`) | failing values, until the save COPYs them | `FAILURES_STORED_PER_CHECK` per check | at most 3 MiB a check | at most 3 MiB a check |

On the seed, the date buffer never holds much: a date settles the order by the third value in every column whose
check passes, and in the one column whose check fails (Sunrise `Exam_Date`, 8,640 values, 2.6 MiB) the held values
become the stored failures, the same objects. Before the limit, the buffer and the list could hold one value per row
(76 MiB for every date of GV attendance ambiguous, 765 MiB at 10x).

### 2. Partition `raw_records` by group and dataset

Every check pass and build reads one dataset's rows. Partitioned by list on `tenant_id`, then by `dataset`, that read
touches only its own partition, rows of one dataset stay together on disk (the 11.7 s against 18.8 s above), and an
old group or dataset can be detached instead of deleted. It changes the loader's table (the primary key must include
the partition key, so it becomes `(tenant_id, dataset, id)`), so it is the loader's owners' change to make; the
service only needs its `(tenant_id, dataset, source_file COLLATE "C", source_row, id)` index on every partition.

### 3. Incremental, per-file builds

A build today casts every raw row of the dataset. Raw rows arrive a file at a time (term 2 added two files and
changed none), so a rebuild of the same version could copy the previous build's rows for every file whose fingerprint
(row count and highest raw id) is unchanged, cast only the new or changed files, and then run `duplicate_id` across
the whole staging table, which needs only the typed ID columns and their index. After term 2's load, rebuilding
GV exam_marks v1 (activation rebuilds when the raw rows changed) would cast the 10,000 new rows instead of 30,000. A
new version changes the design, so it still casts everything.

### 4. The worker as its own process, fair between groups

`app/worker.py` needs only the settings and a database URL, so it can run as its own process, scaled apart from the
API, with the API's own worker threads turned off (a setting to add: `BUILD_WORKERS` is 1 to 32 today). Two
changes to the claim query make it fair:
- **Take the oldest job of the group with the fewest running jobs**, not the oldest job overall, so one group
  uploading many files can't hold every worker.
- **Cap running jobs per group** (say 2), and order small datasets (by raw row count) before large ones within a
  group, so a 40-row table never waits behind a 2.5-million-row one.
The PostgreSQL queue itself stays: a claim is one indexed `UPDATE ... SKIP LOCKED`, far from a bottleneck at a few
hundred builds a day, and a job's success is recorded in the same transaction as the build's swap. Builds use the database's CPU and memory, so the
number of workers follows the database's capacity, not the API's.

### 5. Clean tables: how many, and a retention rule

Each built version is two tables, three indexes and their TOAST tables: 9 catalog relations, plus one view per
activated dataset (counted in `pg_class`). 50 groups x 4 datasets x 10 built versions a year is 4,000 tables and
18,000 relations, and about 150 GB at 10x if nothing is dropped. PostgreSQL copes with that catalog, but backups,
autovacuum and the disk don't need it. The rule:
- **Keep** the active version, the versions a rollback could return to (the top 3 entries of the activation
  stack), the highest built version (what readers see when nothing is active) and anything built in the last 7 days.
- **Drop the rest nightly**, `_rej` tables first, each under the dataset's lock like a swap. A dropped version reads
  as 409 `not_built` and can be built again at any time: its design is immutable and `raw_records` is kept.
That leaves about 4 built versions per dataset: 800 versions, 1,600 tables, about 60 GB at 10x.

### 6. Stored check failures: retention

Every suggestion stores the failing values of its run 1, and a successful approval adds run 2; runs are append-only
(A31). Measured: GV attendance stores 125 values per suggestion; before A34 it stored 96,071, and 22 suggestions made
2.16 million rows (604 MB with the primary key). At 10x the same dataset stores 1,250.
- **Keep the latest run of every suggestion, and every run of the last 30 days**; delete the rest nightly. A cursor
  names its run, so a client paging a deleted run gets 422 `invalid_cursor` and starts again from the latest one.
- **Partition `check_failures` by month** of the suggestion, so retention drops a partition instead of deleting rows.
- About half of the save's COPY time is the foreign key check per row; at large volumes it can go (the suggestion is
  written in the same transaction).

### 7. PgBouncer, and the advisory lock

At 50 groups the API and the workers would sit behind PgBouncer in transaction mode. What already fits:
- The one advisory lock, per dataset (`app/db/datasets.py`), is `pg_advisory_xact_lock`: it ends with the
  transaction, so it never outlives the server connection PgBouncer lends. It is keyed by `dataset_id`, a surrogate,
  so two groups never share a lock.
- Builds and activation set `work_mem` and their timeouts with `SET LOCAL`; the check pass's
  server-side cursor lives inside its transaction; jobs are claimed with `FOR UPDATE SKIP LOCKED`. Nothing uses
  `LISTEN`.
What would change:
- **The pool sets `statement_timeout` and `application_name` per session** when it opens a connection
  (`app/db/pool.py`). Through PgBouncer they would leak to other clients or be lost. Set them on the database role
  (`ALTER ROLE ... SET statement_timeout`), or with `SET LOCAL` in each transaction.
- **psycopg prepares a statement after its fifth use.** PgBouncer 1.21 or later with `max_prepared_statements`
  handles that; with older versions set `prepare_threshold=None`.
- **SQL readers of `clean.d{id}_current`** should not prepare `SELECT *` (`docs/api-notes.md` section 16).

### 8. Observability

Today: one JSON log line per request (`request_id`, `tenant`, `method`, `path`, `status`, `duration_ms`); one per
check pass (`rows`, `failures`, `fetch_ms`, `checks_ms`, `save_ms`); and the job's timings per build step, stored on
the job and logged with `job_id`. That was enough to take every number on this page. At 50 groups we would add:
- **Metrics**, by group and dataset: request latency by route, check-pass rows a second and peak memory, queue depth
  and the age of the oldest queued job, build time by step, rejected rows a build, activation refusals, and the size
  of schema `clean` and of `check_failures`.
- **Alerts**: the oldest queued job older than 5 minutes; a job claimed again after a crash; a failed build; a build
  that rejects more than its usual share; the disk.
- **Tracing** (OpenTelemetry) from a request to the job it queued, and `pg_stat_statements` for the slowest SQL.

## The 10x dataset

```sql
INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)
SELECT r.tenant_id, 'attendance_x10', 'x' || g || '_' || r.source_file, r.source_row,
       r.row_data || jsonb_build_object('Roll_No', g::text || (r.row_data ->> 'Roll_No'))
  FROM generate_series(0, 9) AS g
 CROSS JOIN LATERAL (SELECT * FROM raw_records
                      WHERE tenant_id = 'green_valley' AND dataset = 'attendance'
                      ORDER BY source_file COLLATE "C", source_row, id) AS r
 ORDER BY g, r.source_file COLLATE "C", r.source_row, r.id;
```

Run it on a test database only (it adds 2.5 million rows), then post `suggestions/term_1/green_valley_attendance.json`
with `dataset` set to `attendance_x10` and build the version it returns.
