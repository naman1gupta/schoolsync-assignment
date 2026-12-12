"""Whether two clean tables can be joined safely (openapi.yaml POST /joins/check).

The database counts (app/db/clean.py join_counts, one SQL statement over per-value counts); this module reads the
request body and judges the counts, so every rule is pinned by a unit test without a database.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from app.domain.design import DesignError, ErrorKind, Fields, InvalidDesign, Meaning


@dataclass(frozen=True, slots=True)
class JoinSide:
    """openapi.yaml JoinSide. `version` None means "the same default as GET rows" (left out, or null: A41)."""

    dataset: str
    column: Meaning
    version: int | None


@dataclass(frozen=True, slots=True)
class JoinRequest:
    left: JoinSide
    right: JoinSide


SIDES: Final = ("left", "right")


def parse_join_request(body: object) -> JoinRequest:
    """The body of POST /joins/check: {left, right}, each {dataset, column (a Meaning), version (optional integer)}.
    Raises InvalidDesign listing every field that is missing or of the wrong type, by path (a 422). Whether the
    dataset, version and column exist is the service's question, asked after this one."""
    if not isinstance(body, Mapping):
        whole = DesignError(ErrorKind.WRONG_TYPE, (), "The body must be a JSON object with left and right.")
        raise InvalidDesign([whole])
    errors: list[DesignError] = []
    sides: list[JoinSide | None] = []
    for name in SIDES:
        raw = body.get(name)
        if raw is None or not isinstance(raw, Mapping):
            kind = ErrorKind.MISSING if name not in body else ErrorKind.WRONG_TYPE
            errors.append(DesignError(kind, (name,), f"{name} is required and must be an object."))
            sides.append(None)
            continue
        fields = Fields(raw, (name,), errors, name)
        dataset = fields.text("dataset", required=True)
        column = fields.choice("column", Meaning, ErrorKind.UNKNOWN_MEANING, required=True)
        version = fields.integer("version")
        sides.append(None if dataset is None or column is None else JoinSide(dataset, column, version))
    left, right = sides
    if errors or left is None or right is None:
        raise InvalidDesign(errors)
    return JoinRequest(left, right)


SAFE_MATCHES: Final = (19, 20)
"""openapi.yaml: safe needs "match_rate is at least 0.95", which is 19/20, so it is compared in integers."""


class JoinKind(StrEnum):
    """openapi.yaml: "kind: one_to_one, many_to_one, one_to_many or many_to_many, from the two uniqueness flags"."""

    ONE_TO_ONE = "one_to_one"
    MANY_TO_ONE = "many_to_one"
    ONE_TO_MANY = "one_to_many"
    MANY_TO_MANY = "many_to_many"


class JoinDecision(StrEnum):
    SAFE = "safe"
    UNSAFE = "unsafe"


@dataclass(frozen=True, slots=True)
class JoinCounts:
    """What the database counts for a join check. Empty values never match, and are not counted as values."""

    left_rows: int
    right_rows: int
    left_unique: bool  # "no non-empty value repeats on that side"
    right_unique: bool
    left_values: int  # left rows with a non-empty value
    matched: int  # of those, the rows that find at least one right row
    double_counts: bool  # "some left row matches more than one right row"

    def __post_init__(self) -> None:
        if not 0 <= self.matched <= self.left_values <= self.left_rows or self.right_rows < 0:
            raise ValueError(f"impossible join counts: {self}")


@dataclass(frozen=True, slots=True)
class JoinCheck:
    """The response of POST /joins/check."""

    left_rows: int
    right_rows: int
    left_unique: bool
    right_unique: bool
    match_rate: float
    kind: JoinKind
    double_counts: bool
    decision: JoinDecision


def join_kind(left_unique: bool, right_unique: bool) -> JoinKind:
    """A side is "one" when its values never repeat, "many" when they do. Left values repeating against unique right
    values (many marks rows to one student) is many_to_one."""
    if left_unique:
        return JoinKind.ONE_TO_ONE if right_unique else JoinKind.ONE_TO_MANY
    return JoinKind.MANY_TO_ONE if right_unique else JoinKind.MANY_TO_MANY


def match_rate(matched: int, left_values: int) -> float:
    """openapi.yaml: "share of left rows (with a non-empty value) that find at least one right row". 0.0 when no left
    row has a value: a join that matches nothing is not 100% matched (A17)."""
    return matched / left_values if left_values else 0.0


def is_safe(counts: JoinCounts) -> bool:
    """openapi.yaml: "safe when double_counts is false and match_rate is at least 0.95". matched / left_values >= 19/20
    exactly when matched * 20 >= left_values * 19; with no left values the rate is 0.0, so unsafe (A17)."""
    wanted, out_of = SAFE_MATCHES
    enough = counts.left_values > 0 and counts.matched * out_of >= counts.left_values * wanted
    return enough and not counts.double_counts


def judge(counts: JoinCounts) -> JoinCheck:
    """The join check's answer, from the database's counts."""
    return JoinCheck(
        left_rows=counts.left_rows,
        right_rows=counts.right_rows,
        left_unique=counts.left_unique,
        right_unique=counts.right_unique,
        match_rate=match_rate(counts.matched, counts.left_values),
        kind=join_kind(counts.left_unique, counts.right_unique),
        double_counts=counts.double_counts,
        decision=JoinDecision.SAFE if is_safe(counts) else JoinDecision.UNSAFE,
    )
