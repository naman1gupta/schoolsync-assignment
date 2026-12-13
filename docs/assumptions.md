# Assumptions

Where the brief and `openapi.yaml` leave room, this file records the reading we chose, why, and the test that pins
it. A1 to A20 keep the numbers of the readings proposed after the data recon (#1 to #20), as decided on 2026-12-12.
A21 onwards came up while building. Every test named here exists: `tests/unit/test_traceability.py` checks.

### A1. Failing values are recorded when the checks run, up to a limit per check
- **Decision.** A check result still carries exact counts and up to 10 `sample_rows`. Each check also stores its
  failing values in `check_failures`, up to `FAILURES_STORED_PER_CHECK` per run (default 10,000; the lowest rows
  first): check index and name, column, `source_file`, `source_row`, raw id and value. They are written with `COPY`
  in the transaction that saves the suggestion, beside `check_failure_counts`: for every failing check, how many
  values failed, how many were stored, and `capped` when the limit left some out. `/failures` shows those counts, so
  a capped check is never mistaken for a complete list. Each check run has a number: the suggestion
  is run 1, and a successful approval adds run 2 beside it, so runs are append-only (A31). An additive endpoint, `GET /v1/tenants/{tenant}/suggestions/{id}/failures`, pages through them. It filters on
  `check` and `column` and uses keyset paging like `/rejected`. Builds still record every rejected value for
  `/rejected`.

  A stored value is what a person needs to find the row. For a column check it is the raw value as received
  (untrimmed; null when the key is missing or holds JSON null). For `id_not_empty` it is the ID's raw parts as a JSON
  array, and for `id_unique` the trimmed ID as a JSON array. `column_exists` and `id_present` fail for the dataset,
  not for a row, so they store nothing. `run_checks` hands most failures to a sink as soon as it finds them; it holds
  `date_ambiguous`'s and `not_empty`'s back (A34). The limit applies where values are collected, held ones included,
  so the check pass's memory for failures is bounded too: at most the limit per check.
- **Why.** Brief rule 1 says to record every value that failed, either way. A `needs_review` suggestion may never be
  built, so recording only at build time would lose those values. Without a limit, one wrong design could store a
  value per row per check: 15 required columns missing from GV attendance would be 3.75 million values. Past 10,000,
  more values of the same check help nobody find the problem, and the build's `/rejected` still lists every rejected
  value.
- **Pinned by.** `tests/unit/test_checks.py::test_every_failing_value_goes_to_the_sink_as_received`,
  `::test_id_not_empty_fails_a_row_with_one_empty_part_and_records_its_parts`,
  `::test_column_exists_fails_when_no_row_has_the_key_and_records_no_row`,
  `::test_a_check_stores_at_most_the_limit_and_says_it_was_capped`, `::test_a_check_with_exactly_the_limit_is_not_capped`,
  `::test_a_limited_run_stores_the_first_values_an_unlimited_run_stores` (Hypothesis),
  `tests/db/test_failure_storage.py::test_absent_required_columns_store_nothing_and_every_check_stays_within_the_cap`,
  `tests/db/test_suggestions_concurrency.py::test_each_check_run_keeps_its_own_failures`,
  `tests/api/test_failures.py::test_every_failing_value_in_order`, `::test_every_page_counts_each_failing_check`,
  `::test_a_check_past_the_store_limit_says_it_was_capped`.

### A2. Activation keeps both the column sums and every student's totals
- **Decision.** Activation compares the new version with the live build of the active version, as `openapi.yaml`
  says ("the currently active version"). With nothing active there is nothing to compare: the first activation is
  never refused (A19; `docs/api-notes.md` section 15). It is refused (409) if any of these hold:
  1. A row loaded by the active version is rejected by the new one (`activation_loses_rows`).
  2. Over rows loaded by both, the sum of a meaning that is an integer or decimal column in both versions differs.
     This is the `openapi.yaml` rule (`activation_changes_totals`).
  3. Both versions have a `student_id` column, and over those same rows any student's total of such a meaning
     changes. Each version groups by its own `student_id`, compared as text (`activation_changes_totals`).
- **Row identity.** Rows are matched on (`source_file`, `source_row`, n), where n numbers the raw rows that share a
  (`source_file`, `source_row`) by raw id, within each build, over its loaded and rejected rows together. Raw ids
  change on a re-seed, so they can't be the key; (`source_file`, `source_row`) is not unique in `raw_records`, and
  joining on it alone would pair each of two rows with both of the other's, doubling sums. Numbering loaded and
  rejected rows together gives a raw row the same n in every version.
- **What is compared.** A meaning numeric in one version and text or date in the other has no sum in both, so it is
  not compared. Columns are compared by meaning, whatever their source column, and reported in the meanings' fixed
  order. Sums are PostgreSQL `numeric` and compared as such; they are reported as exact decimal strings through
  `trim_scale`, so equal sums print the same (`9990.5`, never `9990.50` or `9.9905E3`).
- **Evidence.** The 409 carries up to 10 rejected values, or every changed column's two sums with up to 10 students'
  old and new totals (`docs/api-notes.md` section 6). The detail names the first changed column, then the others.
- **Why.** `openapi.yaml` gives rules 1 and 2. The brief asks that every student's total stay the same, which
  rule 2 misses when changes cancel out (one student +5, another −5). Rule 3 uses only rows loaded by both, so
  integer → decimal can still activate when the new version also loads rows the old one rejected (the half marks).
- **Pinned by.** `tests/db/test_activation.py::test_refused_when_a_loaded_row_would_be_rejected`,
  `::test_refused_when_a_numeric_total_changes`, `::test_refused_when_student_totals_change_but_the_sum_does_not`,
  `::test_integer_to_decimal_keeps_totals_and_activates`, `::test_a_repeated_file_and_row_loses_one_row_not_two`,
  `::test_a_repeated_file_and_row_neither_multiplies_rows_nor_doubles_sums`,
  `::test_sums_are_exact_decimal_strings_without_trailing_zeros`,
  `::test_a_first_activation_compares_nothing_and_is_never_refused`; `tests/unit/test_activation.py`.

### A3. `id_unique` compares trimmed text; the build's `duplicate_id` compares typed values
- **Decision.** Both work as the spec says, and the gap stays visible. The check treats `007` and `7` as different
  IDs. A build that casts both to the integer 7 rejects the later row as `duplicate_id`.
- **Why.** The spec defines both rules. Nothing in the seed hits the gap. `leading_zeros` already sends such a
  design to a person.
- **Pinned by.** `tests/unit/test_checks.py::test_id_unique_compares_trimmed_text`,
  `tests/db/test_build.py::test_duplicate_id_compares_typed_values`.

### A4. `leading_zeros` counts non-empty values
- **Decision.** `checked` is the number of non-empty values. `failed` counts trimmed values matching
  `^[+-]?0[0-9]`, whether or not they convert.
- **Why.** Every other column check counts non-empty values. `0` and `0.5` are fine; `007` and `-01` are not.
- **Pinned by.** `tests/unit/test_checks.py::test_leading_zeros_counts_non_empty_values`,
  `::test_leading_zeros_flags_a_zero_followed_by_a_digit`.

### A5. `sample_rows` lists failures even when the check passes
- **Decision.** It always lists up to 10 of the rows counted in `failed`, lowest first in (`source_file`,
  `source_row`, raw id) order, passed or not.
- **Why.** The 125 bad GV dates pass the 0.1% rule, but a person still needs to find them (brief rule 6, "which
  rows").
- **Pinned by.** `tests/unit/test_checks.py::test_sample_rows_are_the_ten_lowest_failing_rows_in_c_order`,
  `::test_a_passing_check_still_lists_its_failures`,
  `tests/golden/test_seed_numbers.py::test_gv_attendance_has_125_bad_dates_in_250000_and_passes`.

### A6. A day equal to the month counts as ambiguous
- **Decision.** `05/05/2026` is valid both ways round, so `date_ambiguous` counts it as failed.
- **Why.** That is the literal rule ("also a valid date with day and month swapped"), and the value says nothing
  about the order. The check still fails only when every checked value is ambiguous.
- **Pinned by.** `tests/unit/test_checks.py::test_a_day_equal_to_the_month_counts_as_ambiguous`.

### A7. Casting edge cases
- **Decision.** Every value is trimmed of exactly space, `\t`, `\n`, `\r`, `\f` and `\v` first. Digits are ASCII
  `0-9` only.
  - **integer:** `^[+-]?[0-9]+$`, and the value must fit a bigint; otherwise `cannot_convert`.
  - **decimal:** `^[+-]?([0-9]+(\.[0-9]+)?|\.[0-9]+)$`. So `78.5`, `.5`, `+.5` and `100` are valid, while `5.`,
    `1e3`, `1,000` and `.` are not, although PostgreSQL's own cast accepts `5.` and `1e3`. The value is stored as
    `numeric`, never float. It must also fit `numeric`: at most 131,072 digits before the point (leading zeros
    don't count) and 16,383 after. Longer values are `cannot_convert` in both Python and SQL, so nothing can raise
    inside a build.
  - **boolean:** as in `openapi.yaml`, case-insensitive.
  - **date:** the format must match exactly: a 2-digit day and month and a 4-digit year, so `5/7/2026` fails
    `DD/MM/YYYY`. `Mon` is the English `Jan` to `Dec` in any case: `05-JUL-2026` is valid, `05-July-2026` is not.
    The value must be a real calendar date (no `31/02`, no `29/02` outside leap years, no year `0000`).
  - Letters match in ASCII case only. A rule spells each word in both cases (`[Yy][Ee][Ss]`) instead of folding
    case, because Python and PostgreSQL fold some other letters differently: Python's case-insensitive match
    reads `yeſ` (long s) as `yes`.
- **Why.** `openapi.yaml` gives examples, not a grammar, so these are the strict readings. One rule table drives both
  the Python regexes and the SQL expressions, so the two can't drift apart.
- **Pinned by.** `tests/unit/test_casting.py` (an accept/reject table per type, `::test_case_folding_is_ascii_only`,
  `::test_each_pattern_uses_only_syntax_python_and_postgres_read_alike`, Hypothesis round trips),
  `tests/unit/test_domain_matches_contract.py` (formats and boolean words read from `openapi.yaml`),
  `tests/db/test_sqlcast.py::test_python_and_sql_casting_agree` (Hypothesis).

### A8. A rename keeps its meaning and type; its other fields may change
- **Decision.** `column_renamed` means exactly one column removed and one added, with the same meaning and type, as
  `openapi.yaml` says. Its other fields (`format`, `can_be_empty`, `part_of_id`, `empty_values`) may differ, and the
  version's `changes` names each one. A different meaning or type makes the change `other`.
  - A rename is not a removal, so renaming a required column needs no person.
  - Renaming an ID column keeps the ID unchanged. A rename that takes the column out of the ID, or puts it in, changes
    the set of ID columns, so it still needs a person ("the ID changes from Roll_No to no ID").
- **Why.** The contract defines `column_renamed` by meaning and type only. Its catch-all ("any other change to a
  column's fields" is `other`) covers columns kept under the same name; reading it into renames would turn a rename
  with a new `empty_values` into `other` and send it to a person for no reason the contract gives.
- **Pinned by.** `tests/unit/test_versioning.py::test_change_type` (cases `a rename that also changes its type`,
  `a rename that also changes empty_values`, `a rename that also changes can_be_empty`,
  `a date renamed with a new format`, `a renamed column that leaves the ID`, `a renamed column that joins the ID`,
  `a required column renamed`, `an ID column renamed`), `::test_a_renamed_id_column_keeps_the_id`,
  `::test_a_rename_names_the_other_fields_it_changes_and_an_id_change_needs_a_person`.

### A9. What makes two designs the same, and how a version is shown
- **Decision.**
  - The design hash ignores column order and `confidence`.
  - It fills the one default the contract gives: `empty_values` []. (`can_be_empty` and `part_of_id` are required
    fields, so a body without them is a 422.)
  - It compares `empty_values` as a set (sorted, duplicates dropped).
  - It keeps `format` only on date columns.
  - The version detail returns columns in the order of the suggestion that created the version, without
    `confidence`, always with `empty_values` ([] by default), and with `format` only on date columns.
- **Why.** `confidence` is the model's guess, not part of the design. Two suggestions that differ only in order,
  defaults or confidence are the same design (brief rule 8).
- **Pinned by.** `tests/unit/test_versioning.py::test_hash_ignores_confidence_column_order_and_defaults`,
  `::test_the_hash_ignores_column_order_and_confidence` (Hypothesis),
  `::test_a_format_on_a_column_that_is_not_a_date_means_nothing`,
  `tests/unit/test_design.py::test_column_json_is_the_contracts_column`,
  `tests/api/test_change_types.py::test_detail_keeps_the_suggestions_column_order_and_only_the_design`,
  `::test_the_same_design_again_is_the_same_version`.

### A10. "Identical" means identical to the latest version
- **Decision.** Only the latest version counts. Suggesting v1's design again after v2 makes v3.
- **Why.** Versions are a history, and going back to an old design is a real change worth recording.
- **Pinned by.** `tests/api/test_change_types.py::test_going_back_to_an_older_design_is_a_new_version`.

### A11. `change_type` is reported for every decision
- **Decision.** It is computed against the latest version for `approved`, `needs_review` and `rejected` alike.
  It is null only when the design is identical to the latest version. The first version of a dataset never needs a
  person because of its ID, since there is no earlier ID to change.
- **Why.** A reviewer needs to see what would change before approving.
- **Pinned by.** `tests/unit/test_versioning.py::test_first_version_never_needs_a_person_for_its_id`,
  `tests/api/test_suggestions.py::test_a_failing_check_needs_review`,
  `tests/api/test_change_types.py::test_changes_that_need_a_person_wait_for_one`.

### A12. Approving a rejected suggestion, and what a blocked approval leaves
- **Decision.** A `rejected` suggestion goes through the same approval path as `needs_review`: merge, re-check,
  save or 409. A 409 changes nothing. The suggestion keeps its last result and its stored failures. The blocked
  attempt is logged as one JSON line naming the failing checks.
- **Why.** If raw rows with the missing column arrive later, the same approval can now pass. Re-checking is the
  only honest answer.
- **Pinned by.** `tests/api/test_approvals.py::test_a_rejected_suggestion_can_be_approved_only_once_its_column_exists`,
  `::test_data_checks_that_still_fail_are_409_with_the_result` (the 409 body, the log line, nothing saved).

### A13. `limit` outside 1 to 1000 is a 422
- **Decision.** It is a 422 problem, not silently clamped.
- **Why.** A clamped page looks complete to a client that asked for more.
- **Pinned by.** `tests/api/test_rows.py::test_limit_outside_1_to_1000_is_422`.

### A14. 401, then 404, then 422, all decided before routing
- **Decision.**
  - A pure ASGI middleware (`app/api/tenancy.py`) handles every path under `/v1/tenants/`, before routing and
    before the body is read.
  - A missing, empty or unknown key is a 401.
  - A key whose tenant is not the path's tenant is a 404. That covers another school group and a tenant that
    doesn't exist, and the two 404s are identical apart from `request_id`.
  - Only then does FastAPI validate (422).
  - A dependency (`app/api/deps.py`) hands the resolved `TenantContext` to routes. It fails with a 500 if the
    middleware didn't run or the path tenant differs.
- **Why.** FastAPI parses and validates a JSON body before any dependency runs. So a dependency can't stop a
  malformed body on another group's path from getting a 422 instead of a 404, and that 422 would answer a request
  that should never get past tenancy.
- **Pinned by.** `tests/api/test_tenancy.py::test_errors_come_in_the_order_401_then_404_then_422`,
  `::test_malformed_json_on_another_tenants_path_is_404`,
  `::test_other_tenants_404_is_identical_to_an_unknown_tenants_404`, `::test_missing_key_is_401`,
  `::test_unknown_or_empty_key_is_401`, `::test_a_tenant_route_without_the_middleware_fails_loudly`.

### A15. Order and content of `/rejected`
- **Decision.**
  - Items are ordered by `source_file` (C collation), `source_row`, raw id, then column (the source column name, C
    collation). A `duplicate_id` item, whose column is null, is always its row's only item: only rows with no bad
    value take part in the ID comparison. So where null sorts never matters.
  - `value` is the raw value as received, untrimmed, or null if the key is missing.
  - `column` is null only for `duplicate_id`.
- **Why.** `openapi.yaml` orders by file, row and column. The raw id breaks ties between repeated
  (`source_file`, `source_row`) pairs. Showing the value as received is what lets a person fix the source.
- **Pinned by.** `tests/api/test_rejected.py::test_items_are_ordered_and_carry_the_raw_value`,
  `::test_pages_split_inside_a_row_and_after_a_duplicate_without_skipping`,
  `tests/db/test_build.py::test_a_row_with_a_bad_value_never_claims_an_id`.

### A16. Not found, not built, bad cursor
- **Decision.**
  - A dataset with no raw rows and no saved versions, or an unknown version, is a 404.
  - A version with no finished build is a 409 `not_built`.
  - With no `version` parameter, `/rows` reads the active version, else the highest built one. A dataset that has
    raw rows but nothing built (or no saved version yet) is then a 409 `not_built` too: the data is there, and
    saving and building a version is what to do next. Naming a version that was never saved stays a 404.
  - A cursor names its version. Without a `version` parameter, the next page reads the cursor's version even if a
    newer build has become the default since, so a paged read never mixes versions.
  - A cursor used with a different `version` parameter is a 422 `invalid_cursor`.
  - A cursor names its dataset too (a `/failures` cursor, its suggestion), so another dataset's or suggestion's
    cursor is a 422 `invalid_cursor` even when its version or check run has the same number. Found by Phase 7's
    hostile-cursor test: before, such a cursor was accepted and paged this dataset from the other's position.
  - So is any other cursor the service did not write: over 4,096 characters, not base64url JSON, the other
    endpoint's cursor (each names its kind, `rows` or `rejected`), a number outside its column's range, or a valid
    cursor spelled another way (other spacing, key order or base64 padding bits).
- **Why.** A 404 means "nothing here". A 409 means "it exists, but do something first". A cursor is not signed: an
  edited one can only point at another place in data the caller may read anyway, because every query is scoped to
  the tenant and the version. Accepting only the exact spelling keeps anything else out of the queries.
- **Pinned by.** `tests/unit/test_cursors.py::test_garbage_is_an_invalid_cursor`,
  `::test_a_cursor_is_refused_by_another_endpoint`, `::test_an_edited_cursor_is_refused_or_is_exactly_another_cursor`,
  `tests/api/test_versions.py::test_unknown_dataset_is_404`,
  `tests/api/test_rows.py::test_unbuilt_version_is_409_not_built`, `::test_cursor_for_another_version_is_422`,
  `::test_a_dataset_with_raw_rows_but_no_version_is_409_unless_a_version_is_named`,
  `::test_a_cursor_keeps_reading_its_version_when_the_default_moves`,
  `::test_a_bad_cursor_is_422_before_anything_is_looked_up`, `::test_a_cursor_for_another_dataset_is_422`,
  `tests/api/test_failures.py::test_another_suggestions_cursor_is_422_even_with_the_same_run`,
  `tests/api/test_hostile_names.py::test_a_hostile_cursor_is_422`,
  `tests/db/test_build.py::test_the_default_version_is_the_highest_built_one`.

### A17. `match_rate` when no left row has a value
- **Decision.** It is 0.0, so the decision is `unsafe`. `left_rows` and `right_rows` count all rows of each clean
  table. The 0.95 bar is compared in integers (matched × 20 ≥ left values × 19), so rounding can't tip a join that
  matches exactly 95%.
- **Why.** A join that matches nothing is not safe, and 0/0 must not crash or read as 100%.
- **Pinned by.** `tests/unit/test_joins.py::test_no_left_values_means_match_rate_zero_and_unsafe`,
  `::test_safe_needs_no_double_counting_and_a_match_rate_of_at_least_95_percent` (case `exactly 95 percent`).

### A18. Activate blocks, reuses only a fresh build, and gives up with a 503
- **Decision.**
  - The request blocks and answers 200 or 409.
  - It reuses a completed build of that version only if the build's saved raw fingerprint still matches: the count
    and the maximum id of the dataset's raw rows. Otherwise it queues a rebuild and waits for it.
  - After `ACTIVATION_TIMEOUT_S` (default 120, under the public kit's 180 s client timeout), it answers a 503
    `activation_timeout` problem with `Retry-After: 5`. The build keeps running; a retry waits for the same queued or
    running job rather than queueing another, and switches once it is done. A build that fails is a 409 `build_failed` naming the job.
  - The new version is compared with the active version's live build (A2). With nothing active, the contract has
    nothing to compare: the first activation builds if needed and switches. Until then, readers see the default
    (the highest built version), which may already be the new version once its build finishes; the contract's
    default allows that, and `docs/api-notes.md` section 15 proposes closing the gap.
  - A refused activation changes nothing: the pointer, the stack and the view stay as they were.
  - The build and the A2 comparison run outside the per-dataset advisory lock: on 250,000 rows they take seconds,
    and holding the lock would stall the dataset's build swaps and rollbacks. The switch is one short transaction
    under the lock that confirms nothing changed: the active version and both builds it compared (by job id) are
    the same. If any changed, it compares again, against whatever is active now. Then it moves the pointer, pushes
    the stack and recreates `clean.d{id}_current` (A42).
  - The raw fingerprint is checked before the comparison, not again under the lock: raw rows that arrive during an
    activation count as arriving after it, as they would a moment later (the next activation rebuilds).
  - Taking the lock waits at most `SWAP_LOCK_TIMEOUT_MS` per try, with backoff; still busy at the deadline, the
    request answers the same 503.
  - The switch happens only inside a request. Nothing switches behind a client's back.
  - Raw rows deleted since the active build don't block activation: they are absent, not rejected.
  - An in-place `UPDATE` of `row_data` changes neither count nor maximum id, so it is not detected. The loader never
    does this.
- **Why.** `openapi.yaml` gives activate 200 and 409 only, with no job. The fingerprint stops a stale build from
  going live. The timeout bounds the request. Switching only inside a request means nothing ever switches behind a
  client's back. `docs/api-notes.md` proposes 202 with a job instead.
- **Pinned by.** `tests/db/test_activation.py::test_a_stale_build_is_rebuilt_before_activating`,
  `::test_timeout_answers_503_and_a_retry_switches`, `::test_an_unbuilt_version_is_built_then_activated`,
  `::test_a_failed_build_is_409_naming_the_job`, `::test_a_refused_activation_changes_nothing`,
  `::test_an_activation_between_the_check_and_the_switch_is_checked_against`,
  `::test_an_activation_that_keeps_finding_changes_stops_at_its_deadline`,
  `::test_concurrent_activations_serialize_into_one_consistent_stack`;
  `tests/api/test_activation.py::test_activating_the_active_version_is_a_no_op`,
  `::test_readers_never_fail_or_mix_versions_while_versions_switch`.

### A19. Activations form a stack
- **Decision.**
  - Activate pushes; rollback pops. After v1 → v2 → v3, rolling back v3 gives v2, and rolling back v2 gives v1.
  - The bottom of the stack is the first activation. Rollback returns only to a version that was active before, so
    rolling back the first activation is a 409 `nothing_to_roll_back`, and readers stay on it.
  - Only the active version can be rolled back. Rolling back any other version is a 409.
  - Rollback runs no totals check: it returns to a version that was accepted before. It runs under the same lock
    and recreates `clean.d{id}_current` over the version below.
  - The error order on both routes: 401, the tenancy 404, a 422 for a version that is not an integer (as in
    `GET .../versions/{version}`), a 404 for an unknown dataset or version, then 409, then 503.
- **Why.** This is the summary of `openapi.yaml` ("back from this active version to the one active before it"):
  before the first activation, no version was active. Each later step can be undone in order. The brief's "switches
  back to the previous version" could also mean the version readers saw by default; `docs/api-notes.md` section 15
  proposes that reading as a contract change.
- **Pinned by.** `tests/api/test_activation.py::test_rollback_walks_back_down_the_stack`,
  `::test_rollback_with_nothing_below_is_409`, `::test_rollback_of_a_version_that_is_not_active_is_409`,
  `::test_a_first_activation_is_never_refused_and_cannot_be_rolled_back`,
  `::test_a_term_2_version_activates_and_rolls_back_to_term_1_with_readers_throughout`,
  `::test_the_order_is_401_then_404_then_422_then_404_then_409`;
  `tests/db/test_activation.py::test_rolling_back_a_first_activation_is_409`.

### A20. Unusual raw values and request bodies
- **Decision.**
  - A raw value that is a JSON number or boolean is read as its JSON text (`row_data ->> key`). JSON `null` reads
    as no value, so it is empty. The key still counts as present for `column_exists`, as `row_data ? key` does.
  - `empty_values` match the trimmed value exactly, case-sensitive.
  - An ID column with `can_be_empty: true` is accepted, but an empty ID part still fails `id_not_empty`, and the
    build still rejects that row.
  - Extra fields in request bodies are ignored. A `confidence` outside 0 to 1 is a 422.
- **Why.** Each is the narrowest reading of the contract. None of it occurs in the seed, so the hidden tests' `zz_`
  rows are the only other source.
- **Pinned by.** `tests/db/test_raw_stream.py::test_rows_come_in_check_order_with_only_the_present_keys`,
  `tests/unit/test_checks.py::test_empty_values_match_exactly_after_trimming`,
  `::test_column_exists_counts_a_key_holding_json_null`, `::test_an_empty_id_part_also_fails_when_the_column_may_be_empty`,
  `tests/unit/test_design.py::test_accepted` (case `extra fields`), `::test_refused` (cases `confidence above 1`,
  `confidence below 0`), `tests/api/test_suggestions.py::test_extra_fields_are_ignored`,
  `::test_an_invalid_body_is_422` (case `confidence above 1`).

### A21. API keys and path matching
- **Decision.**
  - Keys come from `TENANTS_FILE` (default `seed/tenants.json`), read once at start-up and held as sha256 digests.
  - A presented key is hashed and compared with `hmac.compare_digest` against every stored digest, with no early
    exit. Two keys may map to one tenant (key rotation).
  - The middleware compares the path's tenant segment exactly as the router will see it: percent-decoded,
    case-sensitive, and without any `root_path` a proxy mounts the app under (the same rule as Starlette's router).
  - An `X-Api-Key` header sent more than once counts as missing (401): which copy should count is ambiguous.
  - Every path under `/v1/tenants/` goes through it, including routes that don't exist. So another group's path
    can't be probed for which routes exist.
- **Why.** The key file never sits in memory in the clear. Timing doesn't reveal which key nearly matched.
  Comparing the decoded segment means the tenant the middleware checked is the tenant the route receives.
- **Pinned by.** `tests/unit/test_tenant_keys.py::test_every_stored_key_is_compared_even_after_a_match`,
  `::test_an_unknown_or_empty_key_finds_nothing`, `::test_route_path_is_the_path_the_router_matches`,
  `tests/api/test_tenancy.py::test_unknown_route_on_another_tenants_path_is_404`, `::test_a_key_sent_twice_is_401`,
  `::test_behind_a_root_path_tenancy_still_applies`.

### A22. Problem bodies
- **Decision.**
  - Every error is `application/problem+json` with `type` (`https://schoolsync.dev/problems/<code>`), `title`,
    `status`, `detail` (what to do next) and `request_id`.
  - Validation 422s add `errors`, a list of `{path, message}`. `path` is dotted, starting at the request part:
    `body.columns.0.type`, `query.limit`. Neither repeats the client's input, except that a design error names
    its column by a valid `source_name` (A29).
  - Approval 409s add `result`, as in the contract.
  - Framework 404 and 405 use the codes `not_found` and `method_not_allowed`.
  - Anything unexpected is a 500 `internal_error`, with no trace; the trace goes to the log.
  - One registry (`app/api/problem_codes.py`) gives each code its status and title, so a type's title never varies
    (RFC 9457 asks for that); the raise site writes only the detail, and a missing one becomes the code's next step.
    A framework `HTTPException` other than 404/405 (none is raised today) is `http_error` with the framework's
    status, never a code made up from its phrase. docs/api-notes.md section 14 lists the codes.
- **Why.** RFC 9457 allows extension members. With `request_id`, support can find the log line, and `errors`
  tells a client which field to fix.
- **Pinned by.** `tests/unit/test_problems.py`, `tests/api/test_errors.py::test_unknown_route_is_problem_json_404`,
  `::test_wrong_method_is_problem_json_405`, `::test_validation_422_lists_field_paths`,
  `::test_malformed_json_is_a_422_with_a_path`, `::test_500_has_no_stack_trace`.

### A23. Request IDs
- **Decision.** An incoming `X-Request-ID` is used if it is 1 to 128 characters from `A-Z a-z 0-9 . _ : -`.
  Otherwise a new one is generated (32 hex characters). It is always echoed in the response header, in problem
  bodies and in every log line of the request.
- **Why.** The value is written to logs, and the length bound plus the narrow alphabet stop log injection and log
  bloat.
- **Pinned by.** `tests/unit/test_request_id.py`, `tests/api/test_logging.py::test_x_request_id_is_echoed`,
  `::test_an_unsafe_x_request_id_is_replaced`, `::test_a_request_id_is_generated_when_none_is_sent`.

### A24. Settings: the environment wins over `.env`
- **Decision.**
  - Real environment variables win over `.env`, which wins over the defaults. `.env` is optional.
  - The Makefile never includes `.env`: a Make `-include .env` would override variables the caller set. The app
    reads `.env` through pydantic-settings, and the seed loader and scripts run through `scripts/dotenv_run.py`
    (python-dotenv with `override=False`).
  - Term 2 is loaded with `SEED_TERM=2`, not `TERM`: `TERM` is the terminal's own variable (`xterm-256color`).
- **Why.** `DATABASE_URL=... make test` must mean what it says.
- **Pinned by.** `tests/unit/test_config.py::test_environment_overrides_dotenv`,
  `tests/unit/test_dotenv_run.py::test_the_environment_wins_over_dotenv`.

### A25. `raw_records` belongs to the loader
- **Decision.** The initial migration creates `raw_records` and its index with exactly the loader's DDL and index
  name, all `IF NOT EXISTS`. So `make migrate` then `make seed` works, and so does `make seed` then
  `make migrate`. Downgrade never drops `raw_records`: it holds the schools' data, not ours.
- **Why.** The loader creates the table itself, and `raw_records`' shape is fixed.
- **Pinned by.** `tests/db/test_migrations.py::test_migrate_then_load_seed`, `::test_load_seed_then_migrate`,
  `::test_downgrade_keeps_raw_records`.

### A26. Clean tables are data, not schema
- **Decision.** The migration creates the schema `clean`, the registries and the safe date function. The
  per-version tables (`clean.d{id}_v{n}`, `_rej`, and staging `clean.d{id}_v{n}_b{seq}_{attempt}`, named per
  job and per attempt; see A38) are data that builds create at run time.
  Downgrade drops the schema `clean` with everything in it, since all of it can be rebuilt from `raw_records` and
  the saved versions.
- **Why.** Table names depend on dataset ids and version numbers that only exist at run time.
- **Pinned by.** `tests/db/test_migrations.py::test_upgrade_downgrade_upgrade`.

### A27. Start-up and health
- **Decision.**
  - `make run` (`python -m app`) and the app's lifespan both refuse to start if `alembic_version` is not the
    migration head. The message names both revisions and says to run `make migrate`.
  - `GET /healthz` needs no key. It runs `SELECT 1` and answers 200 `{"status": "ok"}`, or a 503 problem
    `database_unavailable`.
- **Why.** An API on an old schema fails later in confusing ways. A health check that skips the database would
  report healthy while every request fails.
- **Pinned by.** `tests/db/test_startup.py::test_refuses_to_start_on_an_unmigrated_database`,
  `::test_names_both_revisions_when_the_database_is_behind`, `::test_python_m_app_stops_with_one_clear_line`,
  `::test_the_app_itself_refuses_too`, `tests/api/test_health.py::test_healthz_needs_no_key_and_checks_the_database`,
  `::test_healthz_is_503_when_the_database_is_down`.

### A28. When a dataset exists for the versions list
- **Decision.** `GET .../datasets/{dataset}/versions` is a 404 only when the tenant has neither raw rows nor saved
  versions for the dataset. Otherwise it returns the list, oldest first, which may be empty. The dataset name is
  passed to SQL as a parameter, never used as an identifier.
- **Why.** `openapi.yaml` says a dataset exists when it has raw rows. Versions saved before the raw rows were
  deleted are still history worth listing.
- **Pinned by.** `tests/api/test_versions.py::test_unknown_dataset_is_404`,
  `::test_a_dataset_with_raw_rows_but_no_versions_lists_nothing`, `::test_list_is_oldest_first_and_kept_without_raw_rows`,
  `::test_a_hostile_dataset_name_is_only_a_value`.

### A29. Suggestion and approval bodies, beyond the listed 422s
- **Decision.**
  - `null` in an optional field means "left out": `tenant_id`, `format`, `empty_values` (so `[]`), `confidence`,
    `approved_by`, an approval's `columns`, and every field of an override (so no change). A date column still
    needs a valid format, so a null `format` on a date is a 422. `null` in a required field (`dataset`, `columns`,
    `source_name`, `meaning`, `type`, `can_be_empty`, `part_of_id`, an override's `source_name`) is a 422, as a
    missing one is. (Decided on 2026-12-12: an implementation built on optional pydantic fields accepts null, so
    refusing it could only fail a client that sends it.)
  - Free text PostgreSQL can't store is a 422 `unstorable_text`: a NUL character, or half of a surrogate pair (JSON
    can spell `\ud800` alone; UTF-8 can't encode it). This covers `empty_values` too.
  - A date's `format` must be one of the six spellings exactly, case included: `dd/mm/yyyy` is a 422.
  - A `format` on a column that isn't a date is accepted and ignored: it doesn't change the design hash, and the
    version detail leaves it out (A9).
  - `confidence` must be a JSON number from 0 to 1: `true`, `"0.9"` and `NaN` are 422s.
  - An approval may not name the same `source_name` twice (which override wins would be a guess), nor a column the
    suggestion doesn't have.
  - Overrides are merged first, then the merged design is validated like a suggestion. An override that makes a
    column a date without a format, or gives two columns one meaning, is a 422, and nothing is checked.
  - Every error is reported at once, in body order, each with its JSON path. An error names its column by
    `source_name` when that is valid (1 to 200 storable characters) and by position (`columns[3]`) otherwise, so
    an invalid name is never echoed back.
- **Why.** Apart from null, each is the narrowest reading of "a field is missing or of the wrong type". A NUL or a
  lone surrogate would otherwise fail inside the database as a 500. Reporting every error at once saves a client
  round trips.
- **Pinned by.** `tests/unit/test_design.py::test_refused` (a case per rule), `::test_accepted` (the null cases),
  `::test_null_in_an_optional_field_means_left_out`, `::test_overrides_refused`,
  `::test_every_error_is_reported_at_once_in_body_order`, `::test_a_source_name_that_breaks_a_rule_is_never_echoed`,
  `::test_storable_text_has_no_nul_and_no_lone_surrogate`; through the API,
  `tests/api/test_suggestions.py::test_an_invalid_body_is_422` (every case), `::test_null_in_an_optional_field_is_accepted`,
  `::test_every_broken_rule_is_reported_at_once`, `::test_a_422_never_echoes_the_body`,
  `tests/api/test_approvals.py::test_bad_overrides_are_422`, `::test_null_overrides_change_nothing`.

### A30. Reading request bodies
- **Decision.**
  - A request body is read as bytes (`app/api/body.py`) and parsed by the route, not by FastAPI's models: JSON
    first, then the domain's parser (`parse_suggestion`, `parse_approval`, `parse_join_request`), which reports
    every broken rule. The service receives the typed input.
  - More than 1 MiB is a 413 `body_too_large`, decided from `Content-Length` when it is sent and while reading
    otherwise. The largest real suggestion is about 2 KB.
  - An empty body, bytes that aren't UTF-8, invalid JSON, `NaN` or `Infinity`, and nesting deep enough to exhaust
    the parser are each a 422 `invalid_request` with `errors: [{"path": "body", ...}]`.
  - `Content-Type` is not enforced: the body is JSON by contract, whatever the header says.
  - On approve, the route asks the service for the 404 (unknown suggestion) and the 409 (already approved) before
    it parses the body, the order asked for; approve checks both again under its lock. Overrides naming an unknown
    column are a 422 from the service, since only the suggestion knows its columns. Tenancy (401, 404) still comes
    before everything (A14).
- **Why.** Parsing in the route, with the order chosen there, lets approve answer 404 and 409 before it looks at a
  body, which FastAPI's own parsing would not allow, and keeps the services free of the web layer. `NaN` is not JSON (RFC 8259), and Python would otherwise accept it as a confidence. A 415
  for a missing header would only fail a client that sent a correct body, with a status the contract doesn't list.
- **Pinned by.** `tests/api/test_suggestions.py::test_a_body_over_the_limit_is_413`,
  `::test_an_invalid_body_is_422` (cases `an empty body`, `not JSON`, `not UTF-8`, `NaN, which JSON doesn't
  have`, `nested too deep to parse`), `::test_a_json_body_is_read_whatever_its_content_type`,
  `tests/api/test_approvals.py::test_an_approved_suggestion_is_409_even_with_a_bad_body`,
  `::test_an_unknown_suggestion_is_404_even_with_a_bad_body`.

### A31. Check runs, and what `/failures` serves
- **Decision.**
  - `suggestions.run` is the suggestion's latest check run: 1 when suggested, 2 once an approval succeeds. Every
    run's failures stay in `check_failures` under their run number. A blocked approval (409) writes nothing.
  - `GET .../failures` serves the latest run and says which (`run`). Its cursor carries the run, so a client that
    started paging before an approval finishes paging the run it started on. A cursor naming a run the suggestion
    doesn't have is a 422 `invalid_cursor`, like any other bad cursor.
  - Order: the checks' order in the result, then `source_file` (C collation), `source_row`, raw id. Filters are
    exact matches on the check name and the source column name.
  - Query parameters are validated before the suggestion is looked up, so a bad `limit` on an unknown suggestion
    is a 422. A suggestion id that isn't a UUID is the same 404 as an unknown one.
  - `date_ambiguous` stores its values only when it fails (A34).
- **Why.** Append-only runs make a cursor's pages consistent without locks: what it pages through never changes.
- **Pinned by.** `tests/api/test_failures.py::test_every_failing_value_in_order`, `::test_filters`,
  `::test_pages_join_up_to_the_whole_list`, `::test_paging_keeps_the_filter`, `::test_a_cursor_pins_its_check_run`,
  `::test_a_bad_request_is_422`, `::test_an_unknown_or_another_groups_suggestion_is_404`,
  `tests/db/test_suggestions_concurrency.py::test_each_check_run_keeps_its_own_failures`,
  `tests/unit/test_cursors.py::test_a_cursor_is_refused_by_another_endpoint`.

### A32. Saving versions when requests race
- **Decision.**
  - The checks run first, in a read-only transaction of their own, and no lock is held while they run (2 s for
    250,000 rows).
  - Saving is one short transaction. A suggestion takes the dataset's advisory lock
    (`pg_advisory_xact_lock(dataset_id)`), reads the latest version under it, works out the change type and the
    decision, and saves the suggestion, its failures and, if approved, the version.
  - An approval locks the suggestion row (`FOR UPDATE`) first, then the dataset lock, always in that order. A
    suggestion takes only the dataset lock, so no two requests can wait on each other in a cycle. If the row is
    already approved by then, the approval is a 409 `already_approved`; if it changed in any other way while the
    checks ran, a 409 `suggestion_changed`, and the client approves again.
  - The checks see the raw rows as of their own snapshot. Raw rows are only written by the loader, so a suggestion
    racing a load reports the rows it actually checked.
- **Why.** The change type must be computed against the version that will really precede the new one, so it is
  read under the same lock that numbers the new version. Keeping the 2-second scan outside the lock means one
  slow suggestion never holds up another dataset, and holds up its own dataset only for the save.
- **Pinned by.** `tests/db/test_suggestions_concurrency.py::test_concurrent_suggestions_never_skip_or_repeat_a_version`,
  `::test_two_designs_at_the_same_moment_each_compare_with_their_true_predecessor`,
  `::test_one_suggestion_approved_twice_at_once_is_saved_once`, `::test_different_approvals_at_once_keep_a_true_chain`,
  `tests/db/test_raw_stream.py::test_the_dataset_lock_must_be_held_by_a_transaction`. Both concurrency tests fail
  when `datasets.lock` is replaced by a no-op.

### A33. Reading versions
- **Decision.**
  - A dataset name that breaks `^[a-z][a-z0-9_]{0,62}$` can't have versions, so the versions list and detail are a
    404 for it, without a query. A version that isn't an integer is a 422; one that doesn't exist, a 404.
  - Version detail carries one field beyond the contract, `changes`: a sentence on what changed ("Adds Remarks.").
    No other response has extra keys.
- **Why.** The pattern is the contract's own rule for a dataset name. `changes` tells a reviewer what a change type
  means for this version without diffing two designs by hand.
- **Pinned by.** `tests/api/test_change_types.py::test_an_unknown_version_is_404`,
  `::test_a_version_that_is_not_a_number_is_422`, `::test_version_detail_is_the_saved_design_and_what_changed`,
  `tests/api/test_versions.py::test_a_hostile_dataset_name_is_only_a_value`.

### A34. A stored failure is a problem in itself
- **Decision.** `check_failures` (and so `/failures`) holds a value when that value is a problem on its own, up to
  the limit per check (A1).
  - A value failing `type_cast`, `leading_zeros`, `not_empty`, `id_not_empty` or `id_unique` is stored whether or
    not its check passes. GV attendance's 125 unconvertible dates are stored although `type_cast` passes, because
    the build will reject those rows.
  - `not_empty` stores nothing for a column that no row has: `column_exists` fails and says why every row is empty.
    `run_checks` holds `not_empty`'s values until the column first appears, then sends them; if it never does, it
    drops them. Its counts don't change (`failed` = every row).
  - An ambiguous date is stored only when `date_ambiguous` fails. One date that reads only one way settles the
    day/month order for the whole column, and then no ambiguous date is a problem.
  - The check results don't change: `failed` still counts every ambiguous date, and `sample_rows` still lists the
    first ten.
  - `run_checks` holds the ambiguous values until a date settles the order (then drops them and keeps nothing
    more) or until the last row, when it sends them if the check failed. It holds at most the limit
    (`FAILURES_STORED_PER_CHECK`), the lowest rows first. On the term 1 seed a passing column held at most 2.
- **Why.** Decided on 2026-12-12. Storing every ambiguous date of a passing check listed 95,946 harmless values for
  GV attendance and made them most of the cost of saving its suggestion.
- **Pinned by.** `tests/unit/test_checks.py::test_a_failing_date_ambiguous_stores_every_ambiguous_value_after_the_last_row`,
  `::test_a_passing_date_ambiguous_stores_nothing_but_keeps_its_counts`, `::test_held_ambiguous_dates_obey_the_limit`,
  `::test_a_settled_date_ambiguous_stores_nothing_and_is_not_capped`,
  `::test_not_empty_stores_nothing_for_a_column_that_never_appears`,
  `::test_not_empty_stores_the_rows_before_its_column_first_appears`,
  `::test_many_absent_required_columns_store_nothing_and_hold_nothing`,
  `::test_ambiguous_values_are_stored_exactly_when_the_check_fails` (Hypothesis),
  `tests/api/test_failures.py::test_ambiguous_dates_are_listed_only_when_their_check_fails`.

### A35. Why a person is needed: stored, logged and shown after approval, never a seventh key
- **Decision.**
  - `SuggestionResult` keeps exactly the contract's six keys.
  - The reasons (each failing check with its numbers, in result order, then each reason the change needs a person)
    are stored on the suggestion (`suggestions.review_reasons`, internal) and logged with the decision on the
    `suggestion checked` line.
  - When a person approves, the version's `changes` says what changes, who approved it and what they accepted, for
    example "Removes DOB. Approved by ms.rao, accepting: it removes DOB, which could not be empty." What they
    accepted is worked out from the approval's own check run, under the dataset lock, and is also logged on the
    `suggestion approved` line.
- **Why.** Decided on 2026-12-12: the contract is respected, and the improvement is proposed in writing
  (`docs/api-notes.md` section 10).
- **Pinned by.** `tests/unit/test_decisions.py::test_each_failing_check_says_where_and_how_much`,
  `::test_there_are_reasons_exactly_when_the_decision_is_not_approved` (Hypothesis),
  `::test_an_approved_version_says_who_accepted_what`,
  `tests/api/test_change_types.py::test_why_a_person_was_needed_is_stored_logged_and_shown_once_approved`.

### A36. A build's `version` is a JSON Schema integer
- **Decision.** `{"version": 3}` and `{"version": 3.0}` both build version 3. `3.5`, `"3"`, `true`, `null`, a
  missing `version` and a body that isn't an object are a 422 `invalid_request` naming `body.version` (or `body`).
  The 422 comes before the dataset is looked up, so a bad body for an unknown dataset is a 422, not a 404. Version 0
  and versions past the database's integer range are a 404, like any version that was never saved.
- **Why.** `openapi.yaml` says `type: integer`, and JSON Schema counts 3.0 as an integer while a boolean is not a
  number. The working agreement puts 422 before 404.
- **Pinned by.** `tests/api/test_builds.py::test_a_build_needs_an_integer_version`,
  `::test_a_whole_number_written_with_a_point_is_an_integer`, `::test_a_bad_body_is_422_even_for_an_unknown_dataset`,
  `::test_an_unknown_dataset_or_version_is_404` (cases `version 0`, `a version past int4`).

### A37. Builds of one version run one at a time, and the build asked for last wins
- **Decision.**
  - At most one build of a (dataset, version) runs at a time: a unique partial index on running jobs enforces it,
    and the claim skips a version that already has a running build. Builds of other versions and datasets run side
    by side, up to `BUILD_WORKERS`.
  - Jobs are claimed in the order they were asked for (`jobs.seq`). When a build is about to swap its tables in, it
    checks which job built the live tables. If that job was asked for later, this build is `failed` with "Superseded:
    job <id> of this version finished first and is live, so readers already see current data; this build's tables
    were discarded." So the live tables never go back to an older request. `failed` is the closest status the
    contract has; `docs/api-notes.md` section 11 proposes a `superseded` status.
  - Each build reads the raw rows as they are when it runs (A40).
- **Why.** Two builds of one version differ only if the raw rows changed in between, and then the later request is
  the one that reflects them. Running them one at a time stops two large builds competing for the same tables. The
  swap's check covers what queueing can't: a worker that stalls, loses its job to a re-claim (A38) and wakes up
  after a later build has finished.
- **Pinned by.** `tests/db/test_build.py::test_one_build_of_a_version_runs_at_a_time_and_the_newer_one_wins`,
  `::test_an_older_build_never_replaces_a_newer_one`,
  `tests/db/test_worker.py::test_builds_of_one_version_run_one_after_another_and_the_last_asked_wins`.

### A38. Interrupted builds: heartbeats, re-claims and a limit of three
- **Decision.**
  - A worker heartbeats its running jobs every `JOB_HEARTBEAT_S` (2 s) from a connection of its own, so a long SQL
    statement never delays it. A running job with no heartbeat for `JOB_STALE_AFTER_S` (30 s) is stale, and any
    worker re-claims it before it takes new work.
  - Every claim is a new attempt, and the attempt number fences the job. The swap locks the job's row and goes
    ahead only if the job is still running under this attempt. A worker that lost its claim drops its own staging
    tables and changes nothing.
  - Staging tables are named per job and attempt (`_b{seq}_{attempt}`), so two attempts never share a table. A
    sweep, at start-up and after every job, drops staging tables whose attempt is no longer running.
  - A job whose worker crashed on its third attempt (`JOB_MAX_ATTEMPTS`) is failed with a sentence saying so, and
    its tables are dropped.
  - A graceful stop does not use up an attempt. A stop gives running builds 10 s in all, then cancels their
    statements and puts the jobs back in the queue. The claim stays counted in `attempts`, the fencing token, which
    only grows, and `jobs.stops` takes it back off the crash count: a job is given up when `attempts - stops`
    reaches the limit (migration 0006).
- **Why.** A build that keeps killing its worker must stop being retried, and three tries tell a crash loop from
  bad luck. A deploy (a graceful stop) is not the build's fault, so it never fails a job by itself.
- **Pinned by.** `tests/db/test_worker.py::test_a_stale_job_is_reclaimed_and_finishes`,
  `::test_a_job_interrupted_too_often_is_given_up_and_its_tables_dropped`,
  `::test_the_sweep_drops_orphans_and_keeps_running_attempts`, `::test_the_heartbeat_keeps_a_long_build_alive`,
  `::test_stopping_requeues_a_build_that_does_not_finish_in_time`, `::test_graceful_stops_never_use_up_attempts`
  (three stops, then a crash, and the job still succeeds), `::test_only_crashes_count_towards_the_limit`,
  `tests/db/test_build.py::test_a_worker_that_lost_its_claim_changes_nothing`.

### A39. What a job shows, and how a build fails
- **Decision.**
  - A job has exactly the contract's eight keys. `rows_received`, `rows_loaded` and `rows_rejected` are null until
    the job succeeds; `error` is null unless it failed.
  - A failed job's `error` is one plain sentence saying what happened and what to do next. A step that runs past
    `BUILD_STATEMENT_TIMEOUT_MS` names that setting. A swap that still can't get its locks after `SWAP_RETRIES` tries
    (each waits `SWAP_LOCK_TIMEOUT_MS`, with jittered backoff in between) says the dataset stayed busy and to build
    again. Anything unexpected says to start again and report the `job_id`. The traceback goes only to the logs,
    with the `job_id`.
  - Before it swaps, a build checks that rows received = loaded + rejected, from three separate counts (rows read
    into the temp table, the INSERT's row count, and distinct raw ids among the rejections). A mismatch fails the
    job and swaps nothing. `clean_tables` also has a CHECK constraint on the same sum.
  - A failed build leaves no staging tables, and the live tables are untouched.
  - Each step's time is stored in an internal `jobs.timings` column, which `make bench` reads. The Job doesn't show
    it.
  - An unknown job id, a malformed one and another tenant's all get the same 404.
- **Why.** The contract's Job has no room for details, and a person reading `error` needs the next step, not a
  stack trace.
- **Pinned by.** `tests/db/test_build.py::test_a_job_shows_null_counts_and_error_until_it_succeeds`,
  `::test_a_build_that_runs_out_of_time_fails_with_a_plain_sentence`,
  `::test_a_swap_that_never_gets_its_locks_fails_and_changes_nothing`,
  `::test_an_unexpected_failure_shows_no_details_and_keeps_nothing`,
  `::test_counts_that_do_not_add_up_fail_loudly_and_swap_nothing`,
  `tests/api/test_builds.py::test_a_failed_job_says_what_to_do_in_one_sentence`,
  `::test_an_unknown_malformed_or_other_tenants_job_is_the_same_404`,
  `tests/db/test_worker.py::test_a_failed_build_logs_its_traceback_with_the_job_id_and_shows_one_sentence`.

### A40. A build reads the raw rows as they are when it runs
- **Decision.**
  - A build reads the dataset's raw rows when its job runs, not as they were when the version was saved. A rebuild
    after more raw rows arrive includes them.
  - Each build saves the count and the highest id of the rows it read (the fingerprint activation compares, A18).
  - A column that is in no raw row at all is simply empty. If it is required, every row is rejected as
    `empty_not_allowed`; if not, every row loads it as null. Either way the version builds.
- **Why.** The spec says missing columns are just empty, and a build is meant to show the data as it is now.
- **Pinned by.** `tests/db/test_build.py::test_building_again_replaces_and_reads_the_raw_rows_as_they_are_now`,
  `::test_the_fingerprint_is_what_the_build_read`, `::test_a_version_whose_columns_appear_in_no_raw_row_still_builds`.

### A41. Join checks: what each field counts, the order of answers, and how it is counted
- **Decision.**
  - `left_rows` and `right_rows` count every row of that side's clean table, empty values included.
  - A side is unique when no non-empty value is in more than one row. Empty values are never a repeat.
  - `match_rate` = left rows with a non-empty value that match at least one right row, divided by left rows with a
    non-empty value; 0.0 when there are none (A17).
  - `double_counts`: some left row matches more than one right row. A repeated right value that no left row matches
    makes `right_unique` false but double-counts nothing, so a `one_to_many` join can be `safe`.
  - `decision` is `safe` exactly when `double_counts` is false and matched × 20 ≥ left values × 19, in integers, so
    exactly 0.95 is safe.
  - Values compare as their clean types: integers as numbers (`007` = `7`), decimals as numerics (`1.0` = `1.00`),
    text exactly as loaded (trimmed, case kept), dates and booleans as such. Empty values (NULL) never match.
  - Two columns of different types are a 422, integer against decimal included, as the contract says: comparing
    them would need a cast the contract doesn't define. Confirmed with the reviewer; `docs/api-notes.md` section 13
    proposes comparing integer and decimal by value.
  - A side without a `version`, or with `version: null` (left out, as in every optional field), reads the same
    default as `GET rows`. A version is a JSON Schema integer (A36). `JoinSide.dataset` has no pattern, so any
    string is accepted and an odd name is just an unknown dataset (404).
  - The order of answers: the body's shape (422 `invalid_request`), then an unknown dataset or version (404, left
    side first), then a column that isn't in a side's version or two columns of different types (422
    `invalid_join`, read from the saved designs, so no build is needed), then a side with no completed build (409
    `not_built`, left first). A side with no version named and nothing built has no design to check, so it can
    only be a 409. Every detail names the side, and the dataset, version and column it means.
  - A self-join (the same dataset and version on both sides) is counted like any other.
  - It is counted in one SQL statement from per-value counts: each side is grouped by value and only the two
    aggregates are joined, never the rows, so the work stays linear in the two tables' rows (`docs/scaling.md`).
  - One log line, `join checked`, carries counts only: the response's counts, how many distinct right values repeat
    and are matched (each one a double count), and how many distinct left values match nothing. Never the values:
    they are student ids, personal data a log must not hold. The response keeps exactly the contract's eight keys;
    `docs/api-notes.md` section 12 proposes an `examples` field for the client that asked.
- **Why.** The contract words each field; these are the narrowest readings of those words, and the order puts the
  answer that can never succeed (422) before the one that only needs a build (409).
- **Pinned by.** `tests/unit/test_joins.py::test_kind_comes_from_the_two_uniqueness_flags`,
  `::test_safe_needs_no_double_counting_and_a_match_rate_of_at_least_95_percent`,
  `::test_a_version_is_an_optional_integer`, `::test_a_body_of_the_wrong_shape_is_refused_by_path`,
  `tests/db/test_join_counts.py::test_integer_columns_count_as_the_definitions_say`,
  `::test_text_columns_compare_exactly`, `::test_a_self_join_counts_one_table_against_itself` (Hypothesis, against
  the definitions applied in Python), `::test_the_log_counts_distinct_matched_repeats_and_unmatched_left_values`,
  `tests/api/test_joins.py::test_every_kind`, `::test_exactly_95_percent_is_safe_and_just_below_is_not`,
  `::test_match_rate_is_zero_when_no_left_value_is_non_empty`, `::test_empty_values_never_match_but_are_rows`,
  `::test_integers_match_as_numbers`, `::test_text_matches_exactly_after_trimming`,
  `::test_a_matched_repeated_right_value_double_counts`,
  `::test_an_unmatched_repeated_right_value_does_not_double_count`, `::test_explicit_versions_pin_each_side`,
  `::test_a_self_join_works`, `::test_a_version_written_with_a_point_or_null_is_read_as_given`,
  `::test_one_log_line_carries_counts_and_no_values`, `::test_the_order_is_shape_then_404_then_422_then_409`.

### A42. `clean.d{id}_current` follows the active version
- **Decision.**
  - The view shows the active version's live table: `source_file`, `source_row` and the meaning columns, not
    `raw_id`.
  - Activate and rollback drop and create it in the transaction that moves the pointer. A rebuild of the active
    version drops it before the table swap and creates it after, in the same transaction, under the dataset lock
    the switch also takes. Nothing uses `DROP ... CASCADE` or `CREATE OR REPLACE VIEW` (which can't drop columns).
  - The view is the only object built on a clean table, so a rebuild of a version that is not active never meets
    one.
- **Why.** ADR 0001 decision 7 includes the view, for SQL consumers. Without the drop in the swap, `DROP TABLE` of the old
  build fails while the view reads it; with `CASCADE` the view would vanish silently. A prepared `SELECT *` must be
  prepared again when the columns change (`docs/api-notes.md` section 16).
- **Pinned by.** `tests/db/test_activation.py::test_the_view_follows_activate_rollback_and_a_rebuild_of_the_active_version`,
  `::test_nothing_else_depends_on_a_clean_table`,
  `::test_a_prepared_select_star_must_be_prepared_again_after_the_views_columns_change`;
  `tests/api/test_activation.py::test_readers_never_fail_or_mix_versions_while_versions_switch` (two SQL readers).
