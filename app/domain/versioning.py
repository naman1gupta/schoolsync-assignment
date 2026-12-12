"""Versions of a dataset's design: when two designs are the same, and how a new one differs from the latest.

canonicalize and design_hash implement brief rule 8 with A9: the hash ignores confidence and column order. diff
implements openapi.yaml ChangeType with A8 (a rename is strict, and is not a removal) and A11 (a first version needs
no person for its ID).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, fields, replace
from enum import StrEnum

from app.domain.casting import ColumnType
from app.domain.design import Column


class ChangeType(StrEnum):
    """openapi.yaml ChangeType: the change from the dataset's latest saved version, matching columns by source_name."""

    FIRST_VERSION = "first_version"
    COLUMN_ADDED = "column_added"
    COLUMN_REMOVED = "column_removed"
    COLUMN_RENAMED = "column_renamed"
    TYPE_WIDENED = "type_widened"
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class Change:
    """How a design differs from the latest version.

    `change_type` is None when the design is identical, and then nothing is saved (brief rule 8). `reasons` says why a
    person must approve, and is empty when `needs_person` is false. `summary` is one line saying what changes; the
    reasons are kept apart, so a version saved by a person's approval can say what that person accepted.
    """

    change_type: ChangeType | None
    needs_person: bool
    reasons: tuple[str, ...]
    summary: str


def canonical(column: Column) -> Column:
    """The column as the design hash sees it (A9): confidence dropped, empty_values sorted with repeats dropped, and
    format kept only on a date column (anywhere else it means nothing)."""
    return replace(
        column,
        format=column.format if column.type is ColumnType.DATE else None,
        empty_values=tuple(sorted(set(column.empty_values))),
        confidence=None,
    )


def canonicalize(columns: Iterable[Column]) -> tuple[Column, ...]:
    """The design in canonical form: every column canonical, sorted by source_name."""
    return tuple(sorted((canonical(column) for column in columns), key=lambda column: column.source_name))


def canonical_json(columns: Iterable[Column]) -> str:
    """The canonical design as compact JSON with sorted keys, in ASCII: the bytes design_hash hashes."""
    design = [
        {
            "source_name": column.source_name,
            "meaning": column.meaning.value,
            "type": column.type.value,
            "can_be_empty": column.can_be_empty,
            "part_of_id": column.part_of_id,
            "empty_values": list(column.empty_values),
            **({"format": column.format} if column.type is ColumnType.DATE else {}),
        }
        for column in canonicalize(columns)
    ]
    return json.dumps(design, sort_keys=True, separators=(",", ":"))


def design_hash(columns: Iterable[Column]) -> str:
    """sha256 of canonical_json. Two suggestions that differ only in column order, confidence, the order or repeats of
    empty_values, or a format on a non-date column have the same hash: they are the same design (A9)."""
    return hashlib.sha256(canonical_json(columns).encode("ascii")).hexdigest()


# -- diff -------------------------------------------------------------------------------------------------------


def _show(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, tuple):
        return json.dumps(list(value), ensure_ascii=False)
    return "none" if value is None else str(value)


def _field_changes(old: Column, new: Column) -> list[str]:
    """What changed in a column, field by field: ["type from integer to text", ...]."""
    return [
        f"{field.name} from {_show(getattr(old, field.name))} to {_show(getattr(new, field.name))}"
        for field in fields(Column)
        if getattr(old, field.name) != getattr(new, field.name)
    ]


def _ids(columns: Mapping[str, Column]) -> list[str]:
    return [name for name, column in columns.items() if column.part_of_id]


def _id_label(names: Sequence[str]) -> str:
    return " + ".join(names) if names else "no ID"


def _renamed(old: Column, new: Column) -> bool:
    """openapi.yaml: "column_renamed: exactly one column removed and one added, with the same meaning and type" (A8).
    Its other fields may differ; the summary names them, and an ID change still needs a person."""
    return old.meaning is new.meaning and old.type is new.type


def _widened(old: Column, new: Column) -> bool:
    """type_widened: "the only changes are integer → decimal"."""
    return old.type is ColumnType.INTEGER and new.type is ColumnType.DECIMAL and replace(old, type=new.type) == new


def diff(previous: Sequence[Column] | None, new: Sequence[Column]) -> Change:
    """The change from the latest version (`previous`, None when there is none) to `new` (openapi.yaml ChangeType).

    - first_version: no earlier version. It needs no person: there is no earlier ID to change (A11).
    - column_added: only new columns. column_removed: only columns removed.
    - column_renamed: exactly one column removed and one added, with the same meaning and type (A8).
    - type_widened: the same columns; the only changes are integer to decimal.
    - other: anything else, including any other change to a column's fields.

    It needs a person "when it is other, when it removes a column whose can_be_empty was false, or when the set of ID
    columns changes (a rename of an ID column keeps the ID unchanged)". A rename is not a removal (A8).
    """
    after = {column.source_name: canonical(column) for column in new}
    if previous is None:
        summary = f"First version: {len(after)} columns; the ID is {_id_label(_ids(after))}."
        return Change(ChangeType.FIRST_VERSION, False, (), summary)
    before = {column.source_name: canonical(column) for column in previous}
    added = [name for name in after if name not in before]
    removed = [name for name in before if name not in after]
    changed = [name for name in before if name in after and before[name] != after[name]]
    rename = (removed[0], added[0]) if len(removed) == len(added) == 1 else None
    if not (added or removed or changed):
        return Change(None, False, (), "Identical to the latest version: nothing changes.")
    if added and not removed and not changed:
        change_type = ChangeType.COLUMN_ADDED
    elif removed and not added and not changed:
        change_type = ChangeType.COLUMN_REMOVED
    elif rename is not None and not changed and _renamed(before[rename[0]], after[rename[1]]):
        change_type = ChangeType.COLUMN_RENAMED
    elif changed and not added and not removed and all(_widened(before[name], after[name]) for name in changed):
        change_type = ChangeType.TYPE_WIDENED
    else:
        change_type = ChangeType.OTHER

    parts = []
    if change_type is ChangeType.COLUMN_RENAMED and rename is not None:
        parts.append(f"Renames {rename[0]} to {rename[1]}.")
        also = _field_changes(replace(before[rename[0]], source_name=rename[1]), after[rename[1]])
        parts += [f"Changes {rename[1]}: {'; '.join(also)}."] if also else []
        removed = []  # a rename is not a removal (A8)
        old_ids = [rename[1] if name == rename[0] else name for name in _ids(before)]
    else:
        parts += [f"Adds {', '.join(added)}."] if added else []
        parts += [f"Removes {', '.join(removed)}."] if removed else []
        parts += [f"Changes {name}: {'; '.join(_field_changes(before[name], after[name]))}." for name in changed]
        old_ids = _ids(before)
    new_ids = _ids(after)

    reasons = []
    if change_type is ChangeType.OTHER:
        reasons.append("the change is not one of the kinds that can be approved without a person (other)")
    reasons += [f"it removes {name}, which could not be empty" for name in removed if not before[name].can_be_empty]
    if set(old_ids) != set(new_ids):  # compared under the new name of a renamed column, shown under the old one
        reasons.append(f"the ID changes from {_id_label(_ids(before))} to {_id_label(new_ids)}")
    return Change(change_type, bool(reasons), tuple(reasons), " ".join(parts))
