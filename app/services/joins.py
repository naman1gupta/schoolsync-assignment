"""POST /joins/check: can two clean tables be joined safely?

The order of answers (A41):
  1. the body's shape: a missing or wrong-typed field, an unknown meaning, a version that isn't an integer (422
     invalid_request);
  2. for each side, left first: an unknown dataset, or a version it doesn't have (404);
  3. a column that isn't in a side's version, or two columns of different types (422 invalid_join). Both are read
     from the saved designs, so no build is needed to say so;
  4. a side with no completed build (409 not_built).
422 comes before 409 on purpose: a request that can never succeed is told so before one that only needs a build.
Without a version, a side reads the same default as GET rows (the active version, else the highest built one); a side
with no version named and nothing built has no design to check, so it can only be a 409.

The counting is one SQL statement over per-value counts (app/db/clean.py join_counts); app/domain/joins.py judges the
counts. One log line per check carries the counts and up to 10 example values of each kind; the response carries
exactly the contract's eight keys.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

from app.api.body import parse_json
from app.api.errors import Problem, invalid_design, not_found
from app.api.schemas import JoinCheckOut
from app.db import clean, datasets, raw_records, versions
from app.domain.design import Column, InvalidDesign, is_dataset_name
from app.domain.joins import JoinRequest, JoinSide, judge, parse_join_request

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Side:
    """One side, resolved: the version it reads (None when none was named and nothing is built), that version's
    design, and whether it has a completed build."""

    name: str
    asked: JoinSide
    dataset_id: int | None
    version: int | None
    columns: tuple[Column, ...] | None
    built: bool

    def describe(self) -> str:
        which = f"version {self.version} of dataset" if self.version is not None else "dataset"
        return f"{which} {self.asked.dataset!r}"

    def column(self) -> Column | None:
        return next((column for column in self.columns or () if column.meaning == self.asked.column), None)


def _unknown(tenant: str, name: str, side: JoinSide) -> Problem:
    if side.version is None:
        return not_found(
            f"{name}: there are no raw rows and no saved versions for dataset {side.dataset!r}. Check the name, or "
            "load the dataset's rows first."
        )
    return not_found(
        f"{name}: dataset {side.dataset!r} has no version {side.version}. "
        f"GET /v1/tenants/{tenant}/datasets/{side.dataset}/versions lists the versions it has."
    )


def _resolve(conn: psycopg.Connection, tenant: str, name: str, side: JoinSide) -> _Side:
    """404 for an unknown dataset or version; anything else is decided later, in the order above."""
    dataset_id = datasets.find(conn, tenant, side.dataset) if is_dataset_name(side.dataset) else None
    if dataset_id is None:
        if side.version is not None or not raw_records.dataset_has_raw_rows(conn, tenant, side.dataset):
            raise _unknown(tenant, name, side)
        return _Side(name, side, None, None, None, built=False)  # raw rows, but no version saved yet
    version = side.version
    if version is None:
        version = clean.default_version(conn, tenant, dataset_id)
        if version is None:
            return _Side(name, side, dataset_id, None, None, built=False)
    saved = versions.get(conn, tenant, dataset_id, version)
    if saved is None:
        raise _unknown(tenant, name, side)
    built = clean.is_built(conn, tenant, dataset_id, version)
    return _Side(name, side, dataset_id, version, saved.columns, built)


def _invalid_join(errors: list[dict[str, str]]) -> Problem:
    return Problem(
        422,
        "invalid_join",
        "Invalid join",
        " ".join(error["message"] for error in errors),
        extra={"errors": errors},
    )


def _check_columns(sides: tuple[_Side, _Side]) -> tuple[Column, Column] | None:
    """422 if a side's version has no column with that meaning, or the two columns' types differ. None when a side
    has no version to check (nothing built, none named): that side is a 409."""
    errors = []
    for side in sides:
        if side.columns is not None and side.column() is None:
            meanings = ", ".join(sorted(column.meaning.value for column in side.columns))
            errors.append(
                {
                    "path": f"body.{side.name}.column",
                    "message": (
                        f"{side.name}: {side.describe()} has no column with meaning {side.asked.column.value!r} "
                        f"(it has {meanings}). Name one of those, or a version that has it."
                    ),
                }
            )
    if errors:
        raise _invalid_join(errors)
    left, right = (side.column() for side in sides)
    if left is None or right is None:
        return None
    if left.type != right.type:
        raise _invalid_join(
            [
                {
                    "path": "body",
                    "message": (
                        f"The columns have different types: left {left.meaning.value!r} of "
                        f"{sides[0].describe()} is {left.type.value}, right {right.meaning.value!r} of "
                        f"{sides[1].describe()} is {right.type.value}. Values of different types never match; "
                        "join columns of the same type."
                    ),
                }
            ]
        )
    return left, right


def _not_built(tenant: str, side: _Side) -> Problem:
    dataset = side.asked.dataset
    if side.version is None:
        what = f"{side.name}: dataset {dataset!r} has no completed build, and no version was named."
        build = f'POST /v1/tenants/{tenant}/datasets/{dataset}/builds {{"version": <version>}}'
    else:
        what = f"{side.name}: version {side.version} of dataset {dataset!r} has no completed build yet."
        build = f'POST /v1/tenants/{tenant}/datasets/{dataset}/builds {{"version": {side.version}}}'
    return Problem(
        409, "not_built", "Not built", f"{what} Build it with {build}, wait for the job to succeed, then check again."
    )


def _table(side: _Side) -> sql.Composable:
    if side.dataset_id is None or side.version is None:
        raise RuntimeError("only a built side has a clean table")
    return clean.clean_table(side.dataset_id, side.version)


def check(pool: ConnectionPool, tenant: str, body: bytes) -> JoinCheckOut:
    try:
        request: JoinRequest = parse_join_request(parse_json(body))
    except InvalidDesign as error:
        raise invalid_design(error, "invalid_request", "join check") from None
    with pool.connection() as conn:
        sides = (_resolve(conn, tenant, "left", request.left), _resolve(conn, tenant, "right", request.right))
        columns = _check_columns(sides)
        for side in sides:
            if not side.built:
                raise _not_built(tenant, side)
        if columns is None:
            raise RuntimeError("both sides are built, so both have a design")
        left, right = sides
        stats = clean.join_counts(conn, _table(left), columns[0].meaning.value, _table(right), columns[1].meaning.value)
    result = judge(stats.counts)
    counts = stats.counts
    logger.info(
        "join checked",
        extra={
            "fields": {
                "left": {"dataset": left.asked.dataset, "version": left.version, "column": left.asked.column.value},
                "right": {"dataset": right.asked.dataset, "version": right.version, "column": right.asked.column.value},
                "left_rows": counts.left_rows,
                "right_rows": counts.right_rows,
                "left_values": counts.left_values,
                "matched": counts.matched,
                "match_rate": result.match_rate,
                "kind": result.kind.value,
                "double_counts": counts.double_counts,
                "decision": result.decision.value,
                "repeated_right_matched": stats.repeated_right_matched,
                "unmatched_left": stats.unmatched_left,
            }
        },
    )
    return JoinCheckOut(
        left_rows=result.left_rows,
        right_rows=result.right_rows,
        left_unique=result.left_unique,
        right_unique=result.right_unique,
        match_rate=result.match_rate,
        kind=result.kind.value,
        double_counts=result.double_counts,
        decision=result.decision.value,
    )
