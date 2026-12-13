# API notes

What I'd change in `openapi.yaml`, most important first:
1. Long work should answer 202 with a job: activation today (section 1), and the check pass of a suggestion once files are 10x bigger (section 17, measured at 22 to 30 s).
2. Say why a suggestion needs a person: `review_reasons` on `SuggestionResult` (section 10).
3. Let a date column accept several formats, so real dates in a second format (125 in GV attendance) aren't rejected (section 3).
4. Make joins useful on real IDs: composite keys, examples of the rows that fail, integer-to-decimal by value (sections 4, 12, 13).
5. Name every problem code and every failing value in the contract: the codes (section 14), `GET .../failures` (section 2), `kept` on `duplicate_id` (section 5).

The numbered sections below are the full list: places where we would change or extend `openapi.yaml`. The contract is fixed for this assignment,
so each item says what the service does today and what we propose instead.
- **served:** an addition the service already offers. Nothing in the contract changes for existing clients.
- **proposal:** an idea only. The service follows the contract as written.

## 1. Activate should answer 202 with a job (proposal)

**Today.** `POST .../versions/{version}/activate` can only answer 200 or 409, so the request is synchronous: it
blocks while the version builds (only when it has no build matching the raw rows), compares it with the active version,
and switches. The service waits up to `ACTIVATION_TIMEOUT_S` (default 120, under a typical client's 180 s timeout). After that it answers a 503
`activation_timeout` problem with `Retry-After: 5`. The build keeps running in the background; a retry waits for the
same job instead of queueing another, and switches once it is done (assumption A18). On the seed, the slowest case
(GV attendance, 250,000 rows) builds in about 2 seconds, so the 503 is a safety net, not the normal path.

**Proposal.** Answer 202 with a `job_id`, as builds do, and report the outcome on the job: `succeeded` with the new
`active_version`, or `refused` with the reasons a 409 gives today. Long builds then no longer hold an HTTP request
open, and nothing needs a retry loop.

## 2. Every failing value of a check (served, additive)

**Today.** A check result has counts and at most 10 `sample_rows`. Brief rule 1 says every failing value must be
recorded, and a `needs_review` suggestion may never be built, so `/rejected` can't be the only place to look.

**Served.**
```
GET /v1/tenants/{tenant}/suggestions/{suggestion_id}/failures?check=&column=&limit=&cursor=
200 {"suggestion_id": "...", "run": 1,
     "checks": [{"check": "type_cast", "column": "Date", "failed": 125, "stored": 125, "capped": false}],
     "items": [{"check": "type_cast", "column": "Date",
                "source_file": "gv_attendance_term1.csv", "source_row": 3817, "value": "2026-06-16"}],
     "next_cursor": "..." | null}
```
- **Order.** The order the checks appear in the result, then `source_file` (C collation), `source_row`, raw id.
- **Filters.** `check` (one of the check names) and `column` (a source column name, matched exactly).
- **Paging.** `limit` from 1 to 1000 (default 100); `cursor` is opaque, as for `/rejected`.
- **Errors.** 404 for an unknown suggestion or another group's. 422 for a bad filter, limit or cursor.
- **What is listed.** A value that is a problem in itself (A34): every value failing `type_cast`, `leading_zeros`,
  `not_empty`, `id_not_empty` or `id_unique`, even when its check passes (GV attendance lists its 125 bad dates,
  which the build will reject). Ambiguous dates only when `date_ambiguous` fails: one date that reads only one way
  settles the order for the column. No `not_empty` values for a column that no row has (`column_exists` says
  why). The check results' counts are unaffected.
- **A limit per check.** Each check stores at most `FAILURES_STORED_PER_CHECK` values per run (default 10,000),
  its lowest rows first. `checks` lists, on every page, each failing check the filters select: `failed` (as in the
  result), `stored` and `capped` (true when the limit left values out), so a client knows whether the list is
  complete (A1).
- **Runs.** The failures are stored when the suggestion is checked (run 1). A successful approval re-checks and
  stores its failures as run 2, beside run 1: runs are append-only. The endpoint serves the latest run and says
  which in `run`; a cursor carries its run, so paging that began before an approval finishes on the run it began
  on (assumptions A1 and A31).
- **Shape.** Each `checks` entry has exactly `check`, `column`, `failed`, `stored` and `capped`. Each item has
  exactly `check`, `column`, `source_file`, `source_row` and `value`. `value` is the raw
  value as received (null when missing or JSON null); for `id_not_empty` the ID's raw parts and for `id_unique` the
  trimmed ID, each as a JSON array in a string (`"[\"0001\", \"A\"]"`), so `value` is always a string or
  null. `tests/api/contract.py` holds this schema next to the contract's, so the same response validation covers
  it.

## 3. Several formats per date column (proposal)

**Today.** `format` is a single string. 125 Green Valley attendance marks are written `YYYY-MM-DD` instead of
`DD/MM/YYYY`. They are real dates on real school days, and they get rejected.

**Proposal.** Add `formats: [...]`: the first format that converts a value wins, and `format` stays as a one-item
shorthand. Formats that read the same text differently (`DD/MM/YYYY` with `MM/DD/YYYY`) can't be combined (422), so
the ambiguity check stays meaningful.

## 4. Composite join keys (proposal)

**Today.** A join side has one `column`. Some tables are keyed by two columns together: a per-exam table (one row
per subject and exam, with its date and maximum marks) can be joined to `exam_marks` only on `subject` + `exam`. On
either column alone every value repeats on the right, so the check can only answer `unsafe`, though the pair matches
each mark to exactly one exam.

**Proposal.** Accept `columns: [meaning, ...]` on each side: the same length on both sides, with the same types
pair by pair. An empty part never matches.

## 5. `duplicate_id` should point to the row that was kept (proposal)

**Today.** A `duplicate_id` item has `column` and `value` set to null, so a person can't see which row won.

**Proposal.** Add `kept: {source_file, source_row}` to `duplicate_id` items, and put the ID value (as JSON) in
`value`.

## 6. Extra members in problem bodies (served, additive)

Every problem body carries `request_id`. Validation 422s carry `errors`, a list of `{path, message}` such as
`{"path": "body.columns.0.type", "message": "..."}`. RFC 9457 allows extension members, and clients that only read
`type`, `title`, `status` and `detail` are unaffected (assumption A22).

An activation refusal carries its evidence, so a person can see why without querying (assumption A2):
- `activation_loses_rows`: `active_version`, `rows_lost` (how many rows), and `rows`, up to 10 rejected values
  `{source_file, source_row, column, reason}` in row order.
- `activation_changes_totals`: `active_version`, `rows_compared`, and `totals`, one item per changed column
  `{column, active_sum, new_sum, students_changed, students}`. Sums are exact decimal strings; `students` lists up to
  10 `{student_id, active_total, new_total}`.
- `build_failed`: `job_id` and the job's one-sentence `error`. `activation_timeout`: `job_id`.
  `not_active`: `active_version` (null when none is).

## 7. `GET /healthz` (served, additive)

No key needed. It answers 200 `{"status": "ok"}` when the database responds, otherwise a 503 problem. It sits
outside `/v1/tenants`, so it reveals nothing about any tenant (assumption A27).

## 8. `X-Request-ID` (served, additive)

The service accepts it when it is 1 to 128 characters from `A-Z a-z 0-9 . _ : -`, and generates one otherwise. It is
always echoed in the response (assumption A23).

## 9. The contract is served as written (served, additive)

- `GET /openapi.yaml` returns `openapi.yaml` byte for byte (`application/yaml`).
- `GET /docs` is Swagger UI reading `/openapi.yaml`. Its script and styles load from a CDN in the reader's browser;
  the service itself makes no outbound request.
- Neither needs a key; both sit outside `/v1`.
- FastAPI's generated `/openapi.json` and `/redoc` stay off (`app/main.py`). A second contract, derived from the
  code, would differ from `openapi.yaml` in small ways and mislead clients.

## 10. Say why a suggestion needs a person (proposal)

**Today.** `SuggestionResult` has exactly six keys, so a `needs_review` answer says that a person is needed but not
why. A client has to read the checks, and can't see the reasons that come from the change itself (a removed required
column, a new ID). The service stores the reasons on the suggestion, logs them with the decision, and writes what the
approver accepted into the version's `changes` (A35).

**Proposal.** Add `review_reasons` to `SuggestionResult`: a list of sentences, empty when the decision is
`approved`, for example
```
"review_reasons": [
  "leading_zeros on Roll_No: 2,001 of 2,001 values have a leading zero that a number would drop",
  "the ID changes from Admission No + Att_Date to Admission No"
]
```
It is an addition, so existing clients are unaffected, but a client comparing whole bodies would see it: that is why
it is a contract change to agree on, not something to serve unasked.

## 11. A `superseded` job status (proposal)

**Today.** `Job.status` is one of `queued`, `running`, `succeeded`, `failed`. When an older build of a version
reaches its swap after a newer build of the same version is live, it must not replace it (A37). We report it as
`failed`, with the error "Superseded: job <id> of this version finished first and is live, so readers already see
current data; this build's tables were discarded."

**Proposal.** Add `superseded` to the status enum. Nothing went wrong: the data a reader sees is current. `failed`
invites a retry that would only queue another build of the same data, and a client that alerts on `failed` would
page someone for nothing. With its own status, the counts could also be kept, since the build did finish. Clients
that switch on the status would need to handle a fifth value, so it is a contract change to agree on.

## 12. Examples in a join check (proposal)

**Today.** A join check answers with exactly the contract's eight keys. When it says `double_counts: true` or a low
`match_rate`, the client can't see which values cause it. The `join checked` log line counts them (how many matched
right values repeat, how many left values match nothing) but never lists them: they are student ids, personal data a
log must not hold (A41). For GV marks to students the one repeated value is roll `000417`, entered twice in students
(sections A and C, everything else identical).

**Proposal.** Add an optional `examples` object to the join check's response:
```
"examples": {
  "repeated_right_matched": ["000417"],
  "unmatched_left": []
}
```
Values are shown as text, at most 10 of each, in value order. It turns "unsafe" into something a person can fix in
the source. It is an addition, but a client comparing whole bodies would see it, so it is a contract change to agree
on first.

## 13. Join an integer column to a decimal column by value (proposal)

**Today.** The contract says a join check is a 422 when the two columns' types differ, and we read that literally:
an `integer` column against a `decimal` one is refused (`invalid_join`), even though `3` and `3.0` are the same
number (A41). No seed join meets this: every join column there is a text `student_id`.

**Proposal.** Treat integer and decimal as one numeric family for joins and compare them by value (`3 = 3.0`): both
clean columns are exact (`bigint` and `numeric`), so PostgreSQL compares them without rounding. Every other pair of
different types would still be a 422. It turns a 422 into a 200 for some requests, so it is a contract change to
agree on first. Until then, a client can widen the integer column (a `type_widened` version needs no person) and join
the two decimal columns.

## 14. Problem codes (served)

Every error is `application/problem+json` with `type` = `https://schoolsync.dev/problems/<code>`. One registry,
`app/api/problem_codes.py`, gives each code its status and title (RFC 9457 asks that a type's title not change between
occurrences). The `detail` is written at the raise site: what went wrong this time and what to do next; when the raise
site has nothing more specific to say, it is the code's next step below. `tests/unit/test_problems.py` proves this
table matches the registry, that every problem raised in `app/` uses a registered code, and that every code is used.

| Code | Status | Title | Next step |
|---|---|---|---|
| `unauthorized` | 401 | Missing or unknown API key | Send your school group's API key in the X-Api-Key header. |
| `not_found` | 404 | Not found | Nothing exists at this path. Check the path against the API reference. |
| `method_not_allowed` | 405 | Method not allowed | Use one of the methods the Allow header lists. |
| `already_approved` | 409 | Suggestion already approved | To change the design, send a new suggestion. |
| `approval_blocked` | 409 | Data checks still fail | Change the overrides (or fix the data) so the data checks in result pass, then approve again. |
| `not_built` | 409 | Not built | Build the version with POST .../builds, wait for the job to succeed, then try again. |
| `suggestion_changed` | 409 | Suggestion changed | Read the suggestion again, then approve it again. |
| `activation_changes_totals` | 409 | Activation would change totals | Keep the active version, or check the column's meaning and type in the new version; totals lists the changes. |
| `activation_loses_rows` | 409 | Activation would lose rows | Keep the active version, or change the new version so the rows in rows load; then activate again. |
| `build_failed` | 409 | Build failed | Read the job's error, fix its cause, then activate again: it starts a new build. |
| `not_active` | 409 | Version is not active | Only the active version can be rolled back. Roll back the version that is active. |
| `nothing_to_roll_back` | 409 | Nothing to roll back to | No version was active before this one: activate another version instead. |
| `body_too_large` | 413 | Request body too large | Send a smaller body. |
| `invalid_approval` | 422 | Invalid approval | Fix the fields listed in errors and approve again. |
| `invalid_cursor` | 422 | Invalid cursor | Send the next_cursor of the previous page unchanged, or leave cursor out to start from the first page. |
| `invalid_join` | 422 | Invalid join | Name a column with the same meaning and type on both sides, then check again. |
| `invalid_request` | 422 | Invalid request | Fix the fields listed in errors and send the request again. |
| `invalid_suggestion` | 422 | Invalid suggestion | Fix the fields listed in errors and send the suggestion again. |
| `internal_error` | 500 | Internal server error | Something went wrong on our side. Try again; if it keeps failing, report the request_id. |
| `activation_timeout` | 503 | Activation still building | Send the same request again after Retry-After seconds: the build keeps running, and a retry switches once it is done. |
| `database_unavailable` | 503 | Database unavailable | The service can't reach its database. Try again shortly. |
| `http_error` | as raised | Request failed | The framework refused the request before it reached the service. Check the request against the API reference. |

`http_error` is a safety net: nothing in the service raises another framework `HTTPException`, but if FastAPI or
Starlette ever does, the client gets a problem with the framework's status under this one code (never a code made up
from the status phrase), and the framework's own detail is not echoed.

## 15. The first activation has nothing to compare (proposal)

**The gap.** The contract compares the new version with "the currently active version" and rolls back to "the one
active before it". Before the first activation neither exists, yet readers do see something: `/rows` and
`/joins/check` read the highest built version while nothing is active. So:
- The first activation is never refused. With versions 1 and 2 built and readers on version 2, activating a version 1
  that rejects rows version 2 loads is a 200, and those rows vanish from every read.
- It can't be rolled back: rollback of the first activation is a 409 `nothing_to_roll_back`, though readers saw
  another version just before it.
- While it builds, the new version's own build makes it the highest built version, so readers can get it before it
  is activated.

**What the service does.** What the contract says (assumptions A2, A18, A19): with nothing active, the first
activation builds if needed and switches with no comparison; rolling it back is a 409.

**Proposal.** Compare against what readers see: the active version or, when nothing is active, the default (the
highest built version), and treat that version as the base of the activation stack. The first activation would make
the base active under the dataset lock before it builds (so its own build can't move readers), compare against it,
and rolling the first activation back would return to it. Contract wording: activation compares with "the version
readers currently get"; rollback returns to "the version readers got before". The change is small (a flag marking
the base in the activation log, and that pin before the build): an earlier revision of this service did exactly
this, and went back to the contract's rule because the contract is fixed for this assignment.

## 16. `clean.d{id}_current`: the active version for SQL consumers (served, additive)

For each dataset with an active version, the view `clean.d{dataset_id}_current` shows that version's rows:
`source_file`, `source_row`, then one column per design column, named by its meaning (the same fields as `/rows`).
It is not part of the HTTP contract; it is for SQL consumers such as reports and BI tools, which would otherwise
have to follow the pointer themselves.

- Activate and rollback drop and recreate the view in the same transaction that moves the pointer, so a query sees
  the old version or the new one, never neither and never a mix. A rebuild of the active version recreates it in
  the transaction that swaps the tables in. Nothing uses `DROP ... CASCADE`.
- Its columns change when the active version's design does. A query prepared with `SELECT *` then fails with
  "cached plan must not change result type" (PostgreSQL won't change a prepared statement's columns); name the
  columns, or prepare again (`tests/db/test_activation.py::test_a_prepared_select_star_must_be_prepared_again_after_the_views_columns_change`).
- `raw_id` is not in the view: it changes on a re-seed, and the API never shows it.

## 17. Checking a large dataset should be a job too (proposal)

**Today.** `POST /suggestions` runs every check over every raw row before it answers 201, inside the request. On the
seed that takes 1.6 s for GV attendance (250,000 rows). On a copy ten times bigger (2.5 million rows, measured, see
`docs/scaling.md`) it took 22 to 30 s, and the API process grew by about 520 MB while it ran. That is past many
proxies' 30 s timeout, and a few such requests at once would exhaust the API's memory.

**Proposal.** Keep 201 for small datasets, and let the service answer 202 with a `job_id` above a size it states
(for example 500,000 raw rows): the job runs the checks on the worker and ends with the `SuggestionResult` that a 201
gives today. Clients already poll jobs for builds, so this adds no new mechanism.

## 18. Approve against the version the person saw (proposal)

**Today.** Approve compares the design with the dataset's latest version at approval time, as the contract says.
If another version is saved between the check and the approval, the change the person approves differs from the one
the suggestion showed them. The service records the change it actually saved in the version's `changes`, but it
doesn't stop.

**Proposal.** Accept an optional `expected_version` on approve: the latest version the person reviewed against (or
null for "no version yet"). If the dataset's latest version is no longer that one, answer 409
`suggestion_changed`, naming both versions, and save nothing; the client checks the suggestion again. Left out, the
behaviour stays as it is today.
