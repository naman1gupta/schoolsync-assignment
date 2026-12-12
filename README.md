# SchoolSync

A multi-tenant service that turns schools' raw uploads into clean, typed tables. An AI suggests how each raw table
should be read; SchoolSync checks the suggestion against every raw row, decides whether it can be approved, saves
immutable versions, builds them into clean tables, and serves rows, rejected values and join checks. The bonus adds
activation and rollback of versions without downtime.

The contract is [`openapi.yaml`](openapi.yaml). Read next: [`docs/pull-request.md`](docs/pull-request.md) (what was
built and why), [`docs/adr/0001-schema-registry-and-clean-tables.md`](docs/adr/0001-schema-registry-and-clean-tables.md)
(the design on one page) and [`docs/demo-output.md`](docs/demo-output.md) (every trap in the seed, caught).

## Requirements

- Python 3.11 or later (tested on 3.11 and 3.12). `make setup` finds one and creates `.venv` with pinned versions.
- PostgreSQL 16, running locally: one database for the service and one the tests may wipe. No Docker, and no other
  service.
- A role that owns both databases. `make demo` also needs `CREATEDB` (it creates and drops a throwaway database,
  `schoolsync_demo`, connecting to the `postgres` maintenance database to do so). `make test` and `make test-cycle`
  don't: they wipe and reuse `TEST_DATABASE_URL`.
- `curl` and `jq`, only for the walkthrough below.

## Quick start

Create the role and the two databases (on Homebrew your macOS user is a superuser; on Linux prefix each command with
`sudo -u postgres`):

```bash
psql -d postgres -c "CREATE ROLE schoolsync LOGIN PASSWORD 'schoolsync' CREATEDB"
```

```bash
psql -d postgres -c "CREATE DATABASE schoolsync OWNER schoolsync"
```

```bash
psql -d postgres -c "CREATE DATABASE schoolsync_test OWNER schoolsync"
```

Then, from the repository root:

```bash
cp .env.example .env
```

```bash
make setup migrate seed run
```

The API listens on http://localhost:8000 (`GET /healthz` answers `{"status": "ok"}`). In another terminal:

```bash
make test
```

`make test` runs our unit, golden, db and api tests on `TEST_DATABASE_URL`, then the public tests. If a service
already answers at `BASE_URL`, the public tests run against it and add small `zz_` datasets to its database;
otherwise they get a throwaway server of their own on `TEST_DATABASE_URL`.

The seed, as `make seed` loads it (`SEED_TERM=2 make seed` adds term 2; loading again replaces, never duplicates):

| School group | Table | Rows (term 1) | Term 2 adds | Source files |
| --- | --- | ---: | ---: | --- |
| green_valley | students | 2,001 | 50 (new `House` column) | gv_students_2026.xlsx, gv_new_admissions_nov.xlsx |
| green_valley | classes | 40 | | gv_classes.csv |
| green_valley | attendance | 250,000 | | gv_attendance_term1.csv |
| green_valley | exam_marks | 20,000 | 10,000 (half marks such as 78.5) | gv_marks_term1.xlsx, gv_marks_term2.xlsx |
| sunrise | students | 720 | | Sunrise Student List.xlsx |
| sunrise | classes | 14 | | sunrise_classes.csv |
| sunrise | attendance | 90,000 | | Sunrise Attendance Jun-Nov.csv |
| sunrise | exam_marks | 8,640 | | Sunrise Results.xlsx |

Every value in `raw_records.row_data` is a string exactly as the school sent it. The service never changes
`raw_records`; it owns everything else.

## Try it

On a freshly seeded database, with the service running. Each step prints what matters; drop the `jq` filters to see
whole responses. The keys come from `seed/tenants.json`.

```bash
API=http://localhost:8000/v1/tenants/green_valley
KEY='X-Api-Key: gv_live_7f3a9c51e2'
JSON='Content-Type: application/json'
build() {  # build version $2 of dataset $1, wait for its job, show the counts
  local job
  job=$(curl -s -X POST "$API/datasets/$1/builds" -H "$KEY" -H "$JSON" -d "{\"version\": $2}" | jq -r .job_id)
  until curl -s "$API/jobs/$job" -H "$KEY" | jq -e '.status == "succeeded" or .status == "failed"' > /dev/null; do
    sleep 0.2
  done
  curl -s "$API/jobs/$job" -H "$KEY" | jq -c '{status, rows_received, rows_loaded, rows_rejected}'
}
```

**1. The AI's suggestion for GV students, as written.** It needs a person: every Roll_No has a leading zero that an
integer would drop (2,001 of 2,001), and Roll_No alone repeats at row 418.

```bash
RESULT=$(curl -s -X POST "$API/suggestions" -H "$KEY" -H "$JSON" -d @suggestions/term_1/green_valley_students.json)
echo "$RESULT" | jq -c '{decision, change_type}'
echo "$RESULT" | jq -c '.checks[] | select(.passed | not) | {check, column, checked, failed, first: .sample_rows[0]}'
SID=$(echo "$RESULT" | jq -r .suggestion_id)
```

```text
{"decision":"needs_review","change_type":"first_version"}
{"check":"leading_zeros","column":"Roll_No","checked":2001,"failed":2001,"first":{"source_file":"gv_students_2026.xlsx","source_row":1}}
{"check":"id_unique","column":null,"checked":2001,"failed":1,"first":{"source_file":"gv_students_2026.xlsx","source_row":418}}
```

**2. Approve it with the public kit's fixes:** Roll_No as text, and Section in the ID.

```bash
SV=$(curl -s -X POST "$API/suggestions/$SID/approve" -H "$KEY" -H "$JSON" -d '{"approved_by": "you", "columns": [
  {"source_name": "Roll_No", "type": "text"}, {"source_name": "Section", "part_of_id": true}]}' | jq .version)
```

**3. Build it** (a job on the Postgres-backed worker) and wait for it.

```bash
build students "$SV"
```

```text
{"status":"succeeded","rows_received":2001,"rows_loaded":2001,"rows_rejected":0}
```

**4. Read rows, and rejected values.** GV attendance is approved as written: its 125 unreadable dates are within the
0.1% bar, and its build sets those rows aside.

```bash
curl -s "$API/datasets/students/rows?limit=2" -H "$KEY" | jq -c '.rows[]'
AV=$(curl -s -X POST "$API/suggestions" -H "$KEY" -H "$JSON" -d @suggestions/term_1/green_valley_attendance.json \
  | jq .version)
build attendance "$AV"
curl -s "$API/datasets/attendance/rejected?version=$AV&limit=2" -H "$KEY" | jq -c '.items[]'
```

```text
{"source_file":"gv_students_2026.xlsx","source_row":1,"student_id":"000001","student_name":"Aditya Kulkarni","class":"1","section":"A","date_of_birth":"2020-09-18","admission_date":"2026-06-06"}
{"source_file":"gv_students_2026.xlsx","source_row":2,"student_id":"000002","student_name":"Rohan Reddy","class":"1","section":"A","date_of_birth":"2020-12-11","admission_date":"2026-06-12"}
{"status":"succeeded","rows_received":250000,"rows_loaded":249875,"rows_rejected":125}
{"source_file":"gv_attendance_term1.csv","source_row":3817,"column":"Date","value":"2026-06-16","reason":"cannot_convert"}
{"source_file":"gv_attendance_term1.csv","source_row":7525,"column":"Date","value":"2026-06-18","reason":"cannot_convert"}
```

**5. Check a join before trusting it.** Roll 000417 is in students twice, so joining marks to students on student_id
would count its marks twice: unsafe.

```bash
SID=$(curl -s -X POST "$API/suggestions" -H "$KEY" -H "$JSON" -d @suggestions/term_1/green_valley_exam_marks.json \
  | jq -r .suggestion_id)
MV=$(curl -s -X POST "$API/suggestions/$SID/approve" -H "$KEY" -H "$JSON" -d '{"approved_by": "you", "columns": [
  {"source_name": "Marks", "empty_values": ["AB"]}, {"source_name": "Subject", "part_of_id": true},
  {"source_name": "Exam", "part_of_id": true}]}' | jq .version)
build exam_marks "$MV"
curl -s -X POST "$API/joins/check" -H "$KEY" -H "$JSON" \
  -d '{"left": {"dataset": "exam_marks", "column": "student_id"}, "right": {"dataset": "students", "column": "student_id"}}' | jq -c .
```

```text
{"status":"succeeded","rows_received":20000,"rows_loaded":20000,"rows_rejected":0}
{"left_rows":20000,"right_rows":2001,"left_unique":false,"right_unique":false,"match_rate":1.0,"kind":"many_to_many","double_counts":true,"decision":"unsafe"}
```

**6. Activate and roll back (the bonus).** Term 2 brings half marks; its suggestion widens Marks to decimal and is
approved without a person. Readers stay on version 1 until version 2 is built and checked against it, then switch in
one step; rolling back returns them to version 1.

```bash
SEED_TERM=2 make seed
NV=$(curl -s -X POST "$API/suggestions" -H "$KEY" -H "$JSON" -d @suggestions/term_2/green_valley_exam_marks.json \
  | jq .version)
curl -s "$API/datasets/exam_marks/rows?limit=1" -H "$KEY" | jq .version
curl -s -X POST "$API/datasets/exam_marks/versions/$NV/activate" -H "$KEY" | jq -c .
curl -s "$API/datasets/exam_marks/rows?limit=1" -H "$KEY" | jq .version
curl -s -X POST "$API/datasets/exam_marks/versions/$NV/rollback" -H "$KEY" | jq -c .
curl -s "$API/datasets/exam_marks/rows?limit=1" -H "$KEY" | jq .version
```

```text
1
{"dataset":"exam_marks","active_version":2}
2
{"dataset":"exam_marks","active_version":1}
1
```

`make reset-db` wipes everything the service owns (keeping the raw rows), so you can start the walkthrough again.

## Configuration

Settings come from real environment variables first, then `.env` (optional; see `.env.example`), then the defaults.

| Setting | Default | Meaning |
| --- | --- | --- |
| `DATABASE_URL` | (required) | PostgreSQL URL of the database the service uses |
| `TEST_DATABASE_URL` | (none) | A database the tests may wipe; its name must contain `test` and differ from `DATABASE_URL`'s |
| `TENANTS_FILE` | `seed/tenants.json` | API key to school group; keys are held as SHA-256 digests |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` |
| `HOST` | `127.0.0.1` | Address the API listens on |
| `PORT` | `8000` | Port the API listens on |
| `BUILD_WORKERS` | `2` | Threads that run build jobs (1 to 32) |
| `DB_POOL_MAX` | `10` | Most database connections the API holds |
| `STATEMENT_TIMEOUT_MS` | `30000` | Limit per API statement; 0 = none |
| `ACTIVATION_TIMEOUT_S` | `120` | How long activate waits for a build before answering 503 with `Retry-After`; under a typical client's timeout (the public kit waits 180 s) |
| `FAILURES_STORED_PER_CHECK` | `10000` | The most failing values one check stores per run; counts stay exact, and `GET .../failures` says when a check's values were capped |
| `BUILD_WORK_MEM` | `64MB` | `work_mem` for a build's transaction (sorts, hashes) |
| `BUILD_STATEMENT_TIMEOUT_MS` | `600000` | Limit per build statement; 0 = none |
| `JOB_POLL_S` | `0.2` | How often an idle worker looks for a job |
| `JOB_HEARTBEAT_S` | `2` | How often a running job says it is alive |
| `JOB_STALE_AFTER_S` | `30` | A running job silent this long is claimed again |
| `JOB_MAX_ATTEMPTS` | `3` | Crashed claims of one job before it is failed |
| `SWAP_LOCK_TIMEOUT_MS` | `2000` | How long one swap (or activation switch) waits for its locks |
| `SWAP_RETRIES` | `5` | Swap attempts before a build fails |
| `BASE_URL` | `http://localhost:8000` | Where the public tests and `make bench` find a running service |

`make` also takes `PYTHON` (the interpreter `make setup` uses), `SEED_TERM` (1 or 2), `PYTEST_ARGS` (passed to
pytest, e.g. `PYTEST_ARGS="-k rollback"`) and `RUNS` (for `make bench`).

## Make targets

| Target | What it does |
| --- | --- |
| `make help` | Lists the targets |
| `make setup` | Creates `.venv` with the first Python 3.11+ it finds and installs the pinned dependencies |
| `make migrate` | Brings `DATABASE_URL` to the latest migration |
| `make reset-db` | Wipes what the service owns in `DATABASE_URL` (versions, suggestions, jobs, clean tables); keeps raw rows |
| `make seed` | Loads the raw rows (term 1; `SEED_TERM=2` loads term 2) |
| `make run` | Starts the API on `HOST:PORT`; refuses a database that is not migrated |
| `make test` | Our unit, golden, db and api tests on `TEST_DATABASE_URL`, then the public tests |
| `make test-cycle` | The public tests through the school year on a fresh `TEST_DATABASE_URL`: term 1, then term 2 |
| `make coverage` | The unit tests with branch coverage of `app/domain`, which must stay at 100% |
| `make lint` | ruff (lint and format check) and mypy |
| `make bench` | Times a full build of GV attendance (250,000 rows) against the running service |
| `make demo` | Every seed trap, term 1 then term 2 and the bonus, on a throwaway database; writes `docs/demo-output.md` |

## Architecture

```mermaid
flowchart LR
    client(["client"]) -->|"X-Api-Key"| tenancy["tenancy middleware<br/>app/api/tenancy.py"]
    tenancy --> routes["routes<br/>app/api/routes"]
    routes -->|"typed inputs"| services["services<br/>app/services"]
    services -.->|"ServiceError → problem+json"| routes
    services --> domain["domain rules, pure<br/>app/domain"]
    services --> repos["repositories<br/>app/db"]
    worker["worker threads<br/>app/worker.py"] --> services
    repos --> pg
    subgraph pg ["PostgreSQL 16"]
        raw[("raw_records<br/>(the loader's)")]
        registry[("registry: datasets, schema_versions,<br/>suggestions, check_failures, jobs,<br/>clean_tables, active_versions, activation_log")]
        clean[("schema clean: d{id}_v{n}, d{id}_v{n}_rej,<br/>view d{id}_current")]
    end
```

- **The life of a suggestion.** `POST /suggestions` validates the body, then streams the dataset's raw rows once
  through every check in pure Python (`app/domain/checks.py`), in one read-only transaction. The decision follows
  from the checks and from how the design changes the latest version (`app/domain/decisions.py`,
  `app/domain/versioning.py`). An approved design is saved at once as an immutable version, under a per-dataset
  advisory lock; every failing value is stored for `GET .../failures`. Approving a suggestion that needs a person
  runs the checks again with the person's overrides, and refuses (409) while a data check still fails.
- **The life of a build.** `POST /builds` queues a job; a worker thread claims it with `FOR UPDATE SKIP LOCKED`,
  heartbeats while it runs, and builds set-based in SQL: cast every raw row into a staging table, record every
  rejected value, keep the first row of each duplicate ID, load, index, analyze. Then, in one transaction under the
  dataset lock, the staging tables replace the version's live ones. Readers see the previous complete build until
  that moment. The SQL casts are generated from the same rule table as the Python checks
  (`app/domain/casting.py`), and a Hypothesis test proves they agree.
- **Where tenancy is enforced.** In one place: a pure ASGI middleware (`app/api/tenancy.py`) on every
  `/v1/tenants/{tenant}/` path, before routing and before the body is read. A missing or unknown key is 401;
  a key for another school group is 404, the same 404 as a group that doesn't exist. Every repository function that
  reads a group's own rows (datasets, versions, suggestions, failures, raw rows, jobs as the API reads them) still
  takes the tenant and filters on it. The exceptions are keyed by an id already resolved under the tenant: clean
  tables and views take a `dataset_id` found by `datasets.find(tenant, name)` (`app/db/clean.py`,
  `app/db/activation.py`, `app/db/builds.py`, and `datasets.lock`); the worker's job lifecycle (`app/db/jobs.py`
  `claim`, `heartbeat`, `succeed`, `fail`, `requeue`) serves every group by design and carries each job's tenant
  from its row. Table and column names are only ever built from surrogate ids and a fixed set of meanings through
  `psycopg.sql.Identifier`, never from client strings.

## How wrong suggestions are caught

From [`docs/demo-output.md`](docs/demo-output.md), which `make demo` regenerates:

| Suggestion | Caught by | Outcome |
| --- | --- | --- |
| GV students: Roll_No as integer | `leading_zeros` failed 2,001; `id_unique` failed 1 (row 418) | needs_review; approved with Roll_No text and Section in the ID |
| GV attendance: Date DD/MM/YYYY | `type_cast` failed 125 of 250,000 (within the 0.1% bar) | approved; build 250,000 / 249,875 / 125 |
| GV exam_marks: Marks as integer | `type_cast` failed 160 of 20,000 (`AB`) | needs_review; approved with `AB` empty and ID Roll_No + Subject + Exam |
| Sunrise exam_marks | `date_ambiguous` on Exam_Date; `not_empty` Score failed 95 | needs_review; approved with Score allowed empty |
| Sunrise classes: Std as integer | `type_cast` fails on `LKG`, `UKG` | needs_review; approved with Std as text |
| Term 2, GV exam_marks | Marks integer to decimal | type_widened, approved |
| Term 2, Sunrise students | drops the required DOB | column_removed, needs_review |
| Term 2, Sunrise attendance | drops Att_Date from the ID | ID change, needs_review; `id_unique` fails |
| Joins | GV exam_marks to students | unsafe (roll 000417 entered twice); Sunrise: many_to_one, safe |

## Performance

`make bench` times the check pass and a full build of GV attendance (250,000 rows) against the running service,
and reports the median of `RUNS` runs (3 by default; the numbers below are `RUNS=5 make bench`):

| Step | Median |
| --- | --- |
| Check pass (every check, every raw row) | 1.63 s |
| Build: read and cast | 0.75 s |
| Build: find rejected values and duplicates | 0.40 s |
| Build: load | 0.56 s |
| Build: index and analyze | 0.49 s |
| Build: swap in | 0.01 s |
| **Build, as the job measures it** | **2.15 s** (1.70 to 2.86 s over the 5 runs) |
| Build, as a client polling the job sees it | 2.20 s |

Measured on an Apple M2 (8 cores, 16 GiB), macOS 15, Python 3.12, PostgreSQL 16.16. What breaks first at 50 school
groups and 10x the rows, and what we would change: [`docs/scaling.md`](docs/scaling.md).

## Testing

| Layer | Where | What it proves |
| --- | --- | --- |
| Unit | `tests/unit` | Every rule in `app/domain` (100% branch coverage), the problem-code registry, the static SQL guard (no SQL built from strings), the log checker, the docs' traceability and this README |
| Golden | `tests/golden` | Every public-test number, reproduced from the seed files with no database |
| Database | `tests/db` | Builds, the worker (claims, heartbeats, re-claims), migrations, activation, and Python/SQL casting parity (Hypothesis) on a real PostgreSQL |
| API | `tests/api` | Every endpoint through the app; every response validated against `openapi.yaml`; hostile table and column names; another school group's objects always 404 |
| Logs | `tests/conftest.py`, `tests/logcheck.py` | Every log line of the db and api tests: one JSON object, request or job ids, no API key |
| Public | `tests/public` | The brief's 22 tests, on term 1 (`make test`) and through term 2 (`make test-cycle`) |

The suite has about 1,330 tests and passes on Python 3.11 and 3.12. To run one layer (the db and api layers need
`TEST_DATABASE_URL`, which they wipe):

```bash
.venv/bin/python -m pytest tests/unit
```

```bash
.venv/bin/python -m pytest tests/db -k activation
```

## Operations

- **Logs.** One JSON object per line on stdout: `ts`, `level`, `logger`, `message`, `request_id`, `tenant`, and
  `job_id` in a job's lines. Each request writes one access line with `method`, `path`, `status` and `duration_ms`.
  API keys and tracebacks never reach a response; tracebacks go to the log only.
- **Request ids.** An `X-Request-ID` of up to 128 safe characters is kept, anything else is replaced; the id is
  echoed in the response header and in every problem body.
- **Health.** `GET /healthz` (no key) is 200 when the database answers, 503 when it doesn't.
- **Jobs survive crashes.** A running job heartbeats every `JOB_HEARTBEAT_S`; one silent for `JOB_STALE_AFTER_S` is
  claimed again by any worker (a restarted process included), up to `JOB_MAX_ATTEMPTS` crashed claims; start-up
  itself requeues nothing, it only drops staging tables no running job owns. A graceful stop hands its jobs back
  without using up an attempt.
- **Errors.** Every error is `application/problem+json` with a `type` naming its code and a `detail` saying what to
  do next. The codes: [`docs/api-notes.md` section 14](docs/api-notes.md#14-problem-codes-served).
- **The contract.** `GET /openapi.yaml` returns `openapi.yaml` byte for byte (works offline). `GET /docs` is Swagger
  UI reading it; its scripts load from a CDN, so it needs internet access.

## The bonus: a stable place to read

Activation switches what readers get, all at once, and rollback switches it back:

- **Over HTTP:** `GET .../datasets/{dataset}/rows` with no `version` reads the active version (or, before any
  activation, the highest built one). A cursor pins the version it started with, so a paged read never mixes
  versions, even across a switch.
- **The first activation** compares nothing, because nothing is active yet, and can't be rolled back: that is the
  contract's rule ([`docs/api-notes.md` section 15](docs/api-notes.md) proposes a safer one).
- **Over SQL:** the view `clean.d{id}_current` shows the active version, with the same fields as `/rows`. It exists
  from the dataset's first activation on.
  Find `{id}` with `SELECT dataset_id FROM datasets WHERE tenant_id = 'green_valley' AND name = 'exam_marks'`.
- **Caveat for SQL readers:** the view's columns follow the active design. A statement prepared with `SELECT *`
  fails with "cached plan must not change result type" after a switch that changes them; name the columns, or
  prepare again ([`docs/api-notes.md` section 16](docs/api-notes.md)).

How the switch stays safe: [`docs/assumptions.md`](docs/assumptions.md) A2, A18, A19 and A42.

## Project layout

```
app/
  main.py, __main__.py   app factory (pool and worker lifecycle, middleware, handlers); python -m app
  config.py, logging.py  settings from the environment; JSON logs with request, tenant and job ids
  api/                   tenancy middleware, problem+json errors and codes, body parsing, thin routes
  schemas.py             the contract's response models (pydantic), shared by routes and services
  domain/                pure rules, no I/O: casting, checks, decisions, versioning, joins, cursors, activation
  db/                    repositories (tenant-scoped, or keyed by an id resolved under the tenant), SQL casts, builds, jobs
  services/              orchestration, no web layer: typed inputs in, ServiceError (services/errors.py) out
  worker.py              the Postgres-backed job runner
migrations/              Alembic, raw SQL
scripts/                 bench, demo, public-test runner, test and reset helpers
tests/                   unit, golden, db, api (ours); public (the brief's, unchanged)
docs/                    see below
openapi.yaml, seed/, suggestions/   given with the assignment, unchanged
```

## Troubleshooting

- **`make run` stops with "this code needs revision ... Run: make migrate".** The database is behind the code. Run
  `make migrate`.
- **Connection refused, or `role "schoolsync" does not exist`.** PostgreSQL isn't running (on Homebrew:
  `brew services start postgresql@16`), or the role and databases from the quick start aren't there yet.
- **"refusing to wipe database ...".** `TEST_DATABASE_URL` must name a database whose name contains `test` and that
  is not `DATABASE_URL`'s, because the tests wipe it.
- **`must be owner of schema public` (or of a table) when the tests start.** `make test` recreates the public schema
  of `TEST_DATABASE_URL`'s database, so its role must own that database:
  `psql -d postgres -c "ALTER DATABASE schoolsync_test OWNER TO schoolsync"`.
- **`make test` runs the public tests against your dev server.** Any service answering at `BASE_URL` is used as is.
  Stop it (or set `BASE_URL` elsewhere) to get a throwaway server; and free port 8000 before `make run` if something
  else holds it.
- **`make demo` fails with "permission denied to create database".** Give the role `CREATEDB`:
  `psql -d postgres -c "ALTER ROLE schoolsync CREATEDB"`.

`/docs` showing a blank page means the browser can't reach the CDN; `/openapi.yaml` always works.

## Docs

| File | What it holds |
| --- | --- |
| [`docs/pull-request.md`](docs/pull-request.md) | The pull request: what, how to test, highlights, what's next |
| [`docs/adr/0001-schema-registry-and-clean-tables.md`](docs/adr/0001-schema-registry-and-clean-tables.md) | The main design choices and what was decided against |
| [`docs/assumptions.md`](docs/assumptions.md) | Every reading of an unclear rule (A1 to A42), each pinned by a test |
| [`docs/api-notes.md`](docs/api-notes.md) | Where we would change `openapi.yaml`, the additive endpoints, and the problem codes |
| [`docs/traceability.md`](docs/traceability.md) | Every brief rule, engineering standard and bonus item, mapped to code and tests |
| [`docs/scaling.md`](docs/scaling.md) | 50 school groups and 10x the rows: what breaks first, what to change |
| [`docs/data-recon.md`](docs/data-recon.md) | What the seed holds, with the queries that show it |
| [`docs/demo-output.md`](docs/demo-output.md) | `make demo`'s report: every trap, the joins, the bonus, the timings |
