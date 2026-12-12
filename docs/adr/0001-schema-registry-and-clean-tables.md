# ADR 0001: A schema registry, and one clean table per built version

Status: accepted.

## Context

Schools send raw rows as JSON strings (`raw_records`, owned by the loader). An AI suggests how to read each dataset;
people approve; versions must coexist, build fast, page by key, and switch and roll back without
downtime. Hostile names reaching SQL, or one school group reading another's data, must be impossible by construction.

## Decisions

1. **A registry in plain tables.** `datasets` gives each (group, name) a surrogate id. `schema_versions` is
   append-only (a trigger refuses changes) and saved under a per-dataset advisory lock. History is evidence, and the
   lock makes racing approvals deterministic.
2. **One clean table per built version**: `clean.d{dataset_id}_v{n}` and `_rej`, named only from integers. Columns
   are named by meaning, a fixed enum, always through `sql.Identifier`; `raw_id` is the key. No client string ever
   becomes an identifier, types are native for sums and joins, and versions coexist.
3. **Checks in Python, builds in SQL, one rule table.** The checks stream every raw row once. The build is
   `INSERT ... SELECT`, with casts generated from the same table; a Hypothesis test proves both agree. 2.2 s for
   250,000 rows.
4. **Swap, never update.** A build fills staging tables, then one short transaction under the dataset lock swaps them
   in. Readers always see a complete build.
5. **The queue is PostgreSQL.** A `jobs` table claimed with `FOR UPDATE SKIP LOCKED`, with heartbeats, re-claims
   and an attempt counter fencing out stale workers. Worker threads run in the API process.
6. **Tenancy in one place.** A pure ASGI middleware resolves the key before routing: 401, then a 404 identical to a
   group that doesn't exist. Repositories reading a group's rows still filter on the tenant.
7. **Activation: a pointer, a stack and a view**, switched in one short transaction.

## Decided against

| Alternative | Why not |
| --- | --- |
| One table per dataset with a `version` column | Versions differ in columns and types; rebuilding in place exposes half-built data. |
| JSONB clean tables | Every read re-casts; no typed sums, joins or indexes; bad values surface when read, not built. |
| Celery and Redis | A second service the brief rules out; job state and the swap could no longer share a transaction. |
| An ORM | Per-version tables don't fit models; `psycopg.sql` composes identifiers safely, checked by a static guard. |
| Row-level security instead of the middleware | Needs a setting on every pooled connection and a policy on every per-version table; table owners bypass it unless `FORCE ROW LEVEL SECURITY` is set. |
| LISTEN/NOTIFY for jobs | Notifications are lost while no worker listens; polling every 200 ms suffices. |

## Consequences

- Two tables per built version, kept until dropped. Builds run DDL and take catalog locks; the swap is short and
  bounded by a lock timeout with retries.

## What changes in production

- **Clean tables keep their names and layout**: ids are global, so groups never collide. 50 groups x 4 datasets x
  10 versions x 2 tables = 4,000 tables; a retention rule (active, rollback targets, newest, last 7 days) keeps
  about 1,600.
- **The worker becomes its own process** (the same `app/worker.py`), claiming fairly between groups. The PostgreSQL
  queue stays: one transaction still records a job's success and its swap.
- Row-level security as defence in depth; `raw_records` partitioned by group and dataset; PgBouncer in transaction
  mode (advisory locks are already transaction-scoped; per-session settings move to `SET LOCAL`).

Numbers and the full list: `docs/scaling.md`.
