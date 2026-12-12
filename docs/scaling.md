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
