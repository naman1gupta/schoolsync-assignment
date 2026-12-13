"""A suggested design, and every rule that makes it a 422 (openapi.yaml Suggestion, Column and Approval).

parse_suggestion reads a request body as the JSON decoder left it (dicts, lists, strings, numbers, booleans, None). It
returns a Suggestion or raises InvalidDesign listing EVERY error found, each a DesignError that names the column it is
about. It relies on no framework to have checked the shape first, so each rule is pinned by a unit test here.

parse_approval reads an approval body the same way, and apply_overrides merges it into the suggested columns.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Final, TypeAlias, TypeVar

from app.domain.casting import DATE_FORMATS, ColumnType

DATASET_PATTERN: Final = re.compile("^[a-z][a-z0-9_]{0,62}$")
"""openapi.yaml Suggestion.dataset. Always applied with fullmatch, so "students\\n" does not pass."""

SOURCE_NAME_MAX_LENGTH: Final = 200
"""openapi.yaml Column.source_name: minLength 1, maxLength 200."""

_SURROGATE: Final = re.compile("[\ud800-\udfff]")


class Meaning(StrEnum):
    """openapi.yaml Meaning. A clean table names its columns by meaning, so two columns may not share one."""

    STUDENT_ID = "student_id"
    STUDENT_NAME = "student_name"
    CLASS = "class"
    SECTION = "section"
    DATE_OF_BIRTH = "date_of_birth"
    ADMISSION_DATE = "admission_date"
    HOUSE = "house"
    CLASS_TEACHER = "class_teacher"
    ROOM = "room"
    CLASS_STRENGTH = "class_strength"
    DATE = "date"
    ATTENDANCE_STATUS = "attendance_status"
    SUBJECT = "subject"
    EXAM = "exam"
    EXAM_DATE = "exam_date"
    MARKS = "marks"
    MAX_MARKS = "max_marks"
    REMARKS = "remarks"
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class Column:
    """One column of a design (openapi.yaml Column). `format` matters only for a date; `confidence` is the model's
    guess, kept for the record but no part of the design (A9)."""

    source_name: str
    meaning: Meaning
    type: ColumnType
    can_be_empty: bool
    part_of_id: bool
    format: str | None = None
    empty_values: tuple[str, ...] = ()
    confidence: float | None = None


@dataclass(frozen=True, slots=True)
class Suggestion:
    """A suggestion that passed every 422 rule. The tenant comes from the path, never from the body."""

    dataset: str
    columns: tuple[Column, ...]


@dataclass(frozen=True, slots=True)
class Override:
    """One entry of an approval's `columns`. A field left as None was not given, and keeps the suggested value."""

    source_name: str
    meaning: Meaning | None = None
    type: ColumnType | None = None
    format: str | None = None
    can_be_empty: bool | None = None
    part_of_id: bool | None = None
    empty_values: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class Approval:
    """openapi.yaml Approval: who approved, and the column overrides to merge."""

    approved_by: str | None
    overrides: tuple[Override, ...]


class ErrorKind(StrEnum):
    """Why a design is refused. Each kind is one rule of openapi.yaml, or of the assumption named."""

    WRONG_TYPE = "wrong_type"  # "a field is ... of the wrong type" (null included)
    MISSING = "missing"  # "a field is missing"
    INVALID_DATASET = "invalid_dataset"  # dataset does not match ^[a-z][a-z0-9_]{0,62}$
    TENANT_MISMATCH = "tenant_mismatch"  # "tenant_id is given and differs from the path tenant"
    NO_COLUMNS = "no_columns"  # columns: minItems 1
    INVALID_SOURCE_NAME = "invalid_source_name"  # source_name: minLength 1, maxLength 200
    UNSTORABLE_TEXT = "unstorable_text"  # NUL or an unpaired surrogate (A29)
    UNKNOWN_MEANING = "unknown_meaning"  # "a meaning ... is not in the lists"
    UNKNOWN_TYPE = "unknown_type"  # "a ... type is not in the lists"
    INVALID_CONFIDENCE = "invalid_confidence"  # confidence: minimum 0, maximum 1 (A20)
    DATE_WITHOUT_FORMAT = "date_without_format"  # "a date column has no valid format"
    DUPLICATE_SOURCE_NAME = "duplicate_source_name"  # "two columns share a source_name"
    DUPLICATE_MEANING = "duplicate_meaning"  # "two columns share ... a meaning"
    UNKNOWN_SOURCE_NAME = "unknown_source_name"  # an approval override names no suggested column
    DUPLICATE_OVERRIDE = "duplicate_override"  # an approval names one column twice (A29)


JsonPath: TypeAlias = tuple[str | int, ...]


@dataclass(frozen=True, slots=True)
class DesignError:
    """One reason for a 422. `path` locates the field in the body, e.g. ("columns", 2, "format"). `column` is the
    column's source_name once it is known and valid; the message then names the column by it."""

    kind: ErrorKind
    path: JsonPath
    message: str
    column: str | None = None


class InvalidDesign(ValueError):  # noqa: N818  (it names the input, like InvalidCursor; the 422 is the error)
    """A 422: the design breaks at least one rule. `errors` lists every one found, in body order."""

    def __init__(self, errors: Iterable[DesignError]) -> None:
        self.errors = tuple(errors)
        super().__init__("; ".join(error.message for error in self.errors))


def storable(text: str) -> bool:
    """Whether PostgreSQL text can hold the string (A29). It holds neither NUL (U+0000) nor an unpaired surrogate,
    which has no UTF-8 form. Such a string can never match a raw key or value, and would make the database call fail
    with a 500, so the design is refused with a 422 instead."""
    return "\x00" not in text and _SURROGATE.search(text) is None


def is_dataset_name(name: str) -> bool:
    """openapi.yaml Suggestion.dataset: pattern ^[a-z][a-z0-9_]{0,62}$."""
    return DATASET_PATTERN.fullmatch(name) is not None


def _label(source_name: str | None, index: int) -> str:
    """How a message refers to a column: by its source_name when that is valid, else by its position."""
    if source_name is not None and 1 <= len(source_name) <= SOURCE_NAME_MAX_LENGTH and storable(source_name):
        return f'column "{source_name}"'
    return f"columns[{index}]"


_E = TypeVar("_E", bound=StrEnum)


def json_integer(value: object) -> int | None:
    """`value` as an int if JSON Schema calls it an integer: 3 or 3.0, but not 3.5, "3" or true (A36). Python's bool
    is an int, so it is refused by name."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


class Fields:
    """Reads the fields of one JSON object, recording an error for every field that is missing or of the wrong type.

    Each reader returns the value, or None when the field is absent (not required) or broken (an error recorded).
    """

    def __init__(self, obj: Mapping[str, object], path: JsonPath, errors: list[DesignError], label: str = "") -> None:
        self.obj = obj
        self.path = path
        self.errors = errors
        self.label = label
        self.column: str | None = None

    def error(self, kind: ErrorKind, key: str, message: str) -> None:
        where = f"{self.label}: " if self.label else ""
        self.errors.append(DesignError(kind, (*self.path, key), where + message, self.column))

    def _get(self, key: str, required: bool) -> object | None:
        """The field's value, or None when it is absent or null. Null in an optional field means "left out"; in a
        required field it is an error, as a missing one is (A29)."""
        value = self.obj.get(key)
        if value is None and required:
            if key in self.obj:
                self.error(ErrorKind.WRONG_TYPE, key, f"{key} is required and must not be null.")
            else:
                self.error(ErrorKind.MISSING, key, f"{key} is required.")
        return value

    def text(self, key: str, *, required: bool = False) -> str | None:
        value = self._get(key, required)
        if value is None:
            return None
        if not isinstance(value, str):
            self.error(ErrorKind.WRONG_TYPE, key, f"{key} must be a string.")
            return None
        if not storable(value):
            self.error(ErrorKind.UNSTORABLE_TEXT, key, f"{key} must not contain NUL (U+0000) or an unpaired surrogate.")
            return None
        return value

    def flag(self, key: str, *, required: bool = False) -> bool | None:
        value = self._get(key, required)
        if value is None:
            return None
        if not isinstance(value, bool):
            self.error(ErrorKind.WRONG_TYPE, key, f"{key} must be true or false.")
            return None
        return value

    def choice(self, key: str, choices: type[_E], kind: ErrorKind, *, required: bool = False) -> _E | None:
        value = self.text(key, required=required)
        if value is None:
            return None
        try:
            return choices(value)
        except ValueError:
            allowed = ", ".join(choices)
            self.error(kind, key, f"{key} must be one of: {allowed}.")
            return None

    def items(self, key: str, *, required: bool = False) -> list[object] | None:
        value = self._get(key, required)
        if value is None:
            return None
        if not isinstance(value, list):
            self.error(ErrorKind.WRONG_TYPE, key, f"{key} must be a list.")
            return None
        return value

    def texts(self, key: str) -> tuple[str, ...] | None:
        value = self._get(key, required=False)
        if value is None:
            return None
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            self.error(ErrorKind.WRONG_TYPE, key, f"{key} must be a list of strings.")
            return None
        if not all(storable(item) for item in value):
            self.error(ErrorKind.UNSTORABLE_TEXT, key, f"{key} must not contain NUL (U+0000) or an unpaired surrogate.")
            return None
        return tuple(value)

    def integer(self, key: str, *, required: bool = False) -> int | None:
        value = self._get(key, required)
        if value is None:
            return None
        whole = json_integer(value)
        if whole is None:
            self.error(ErrorKind.WRONG_TYPE, key, f"{key} must be an integer.")
        return whole

    def confidence(self, key: str) -> float | None:
        value = self._get(key, required=False)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int | float):
            self.error(ErrorKind.WRONG_TYPE, key, f"{key} must be a number.")
            return None
        if not 0 <= value <= 1:  # also refuses NaN, which compares false with everything
            self.error(ErrorKind.INVALID_CONFIDENCE, key, f"{key} must be between 0 and 1.")
            return None
        return float(value)


def _parse_column(raw: object, index: int, errors: list[DesignError]) -> Column | None:
    """One entry of a suggestion's `columns` (openapi.yaml Column), or None if it breaks a rule."""
    path: JsonPath = ("columns", index)
    if not isinstance(raw, dict):
        errors.append(DesignError(ErrorKind.WRONG_TYPE, path, f"columns[{index}] must be an object."))
        return None
    before = len(errors)
    fields = Fields(raw, path, errors, _label(None, index))
    source_name = fields.text("source_name", required=True)
    if source_name is not None:
        if 1 <= len(source_name) <= SOURCE_NAME_MAX_LENGTH:
            fields.label, fields.column = _label(source_name, index), source_name
        else:
            fields.error(ErrorKind.INVALID_SOURCE_NAME, "source_name", "source_name must be 1 to 200 characters long.")
    meaning = fields.choice("meaning", Meaning, ErrorKind.UNKNOWN_MEANING, required=True)
    column_type = fields.choice("type", ColumnType, ErrorKind.UNKNOWN_TYPE, required=True)
    date_format = fields.text("format")
    can_be_empty = fields.flag("can_be_empty", required=True)
    part_of_id = fields.flag("part_of_id", required=True)
    empty_values = fields.texts("empty_values")
    confidence = fields.confidence("confidence")
    if (
        len(errors) > before
        or source_name is None
        or meaning is None
        or column_type is None
        or can_be_empty is None
        or part_of_id is None
    ):
        return None
    return Column(
        source_name, meaning, column_type, can_be_empty, part_of_id, date_format, empty_values or (), confidence
    )


def _cross_check(columns: Iterable[tuple[int, Column]]) -> list[DesignError]:
    """The rules that need a whole column, or every column, to decide (openapi.yaml Suggestion):
    "a date column has no valid format", "two columns share a source_name or a meaning"."""
    errors: list[DesignError] = []
    first_with_name: dict[str, int] = {}
    first_with_meaning: dict[Meaning, str] = {}
    for index, column in columns:
        label = _label(column.source_name, index)
        if column.type is ColumnType.DATE and column.format not in DATE_FORMATS:
            message = f"{label}: a date column needs a format, one of: {', '.join(DATE_FORMATS)}."
            errors.append(
                DesignError(ErrorKind.DATE_WITHOUT_FORMAT, ("columns", index, "format"), message, column.source_name)
            )
        if column.source_name in first_with_name:
            first = first_with_name[column.source_name]
            message = f"columns[{index}]: {label} has the same source_name as columns[{first}]."
            errors.append(
                DesignError(
                    ErrorKind.DUPLICATE_SOURCE_NAME, ("columns", index, "source_name"), message, column.source_name
                )
            )
        else:
            first_with_name[column.source_name] = index
        if column.meaning in first_with_meaning:
            message = f"{label}: the meaning {column.meaning} is already used by {first_with_meaning[column.meaning]}."
            errors.append(
                DesignError(ErrorKind.DUPLICATE_MEANING, ("columns", index, "meaning"), message, column.source_name)
            )
        else:
            first_with_meaning[column.meaning] = label
    return errors


def validate_columns(columns: Sequence[Column]) -> list[DesignError]:
    """Every rule a list of well-formed columns can still break; [] when it is a valid design."""
    errors: list[DesignError] = []
    if not columns:
        errors.append(DesignError(ErrorKind.NO_COLUMNS, ("columns",), "columns must list at least one column."))
    return errors + _cross_check(enumerate(columns))


def column_json(column: Column, *, design_only: bool = False) -> dict[str, object]:
    """The column as an openapi.yaml Column object: format only when it has one (the contract's format is a string,
    never null), empty_values always (its default is []), and confidence when known.

    design_only gives the column as a saved version shows it: only what the design hash covers (A9), so no
    confidence, and a format only on a date column. A suggestion keeps everything the client sent: an approval may
    later make that column a date and rely on its format."""
    data: dict[str, object] = {
        "source_name": column.source_name,
        "meaning": column.meaning.value,
        "type": column.type.value,
        "can_be_empty": column.can_be_empty,
        "part_of_id": column.part_of_id,
    }
    if column.format is not None and (column.type is ColumnType.DATE or not design_only):
        data["format"] = column.format
    data["empty_values"] = list(column.empty_values)
    if column.confidence is not None and not design_only:
        data["confidence"] = column.confidence
    return data


def columns_from_json(items: object) -> tuple[Column, ...]:
    """Columns stored with column_json, read back. They were a valid design when stored, so anything else means the
    stored data is corrupt: a ValueError (a 500), never a guess."""
    errors: list[DesignError] = []
    parsed = [_parse_column(item, index, errors) for index, item in enumerate(items if isinstance(items, list) else ())]
    if not isinstance(items, list):
        errors.append(DesignError(ErrorKind.WRONG_TYPE, (), "stored columns must be a list"))
    columns = tuple(column for column in parsed if column is not None)
    errors += validate_columns(columns) if not errors else []
    if errors:
        raise ValueError("stored columns are not a valid design: " + "; ".join(error.message for error in errors))
    return columns


def parse_suggestion(body: object, path_tenant: str) -> Suggestion:
    """openapi.yaml Suggestion: "422 if: a field is missing or of the wrong type, a meaning or type is not in the
    lists, a date column has no valid format, two columns share a source_name or a meaning, or tenant_id is given and
    differs from the path tenant." Also the schema's own limits: the dataset pattern, at least one column, a
    source_name of 1 to 200 characters, a confidence from 0 to 1 (A20); and text PostgreSQL can store (A29).

    Fields the contract does not name are ignored (A20). Raises InvalidDesign with every error found.
    """
    if not isinstance(body, dict):
        raise InvalidDesign([DesignError(ErrorKind.WRONG_TYPE, (), "The body must be a JSON object.")])
    errors: list[DesignError] = []
    fields = Fields(body, (), errors)
    tenant_id = fields.text("tenant_id")
    if tenant_id is not None and tenant_id != path_tenant:
        fields.error(ErrorKind.TENANT_MISMATCH, "tenant_id", "tenant_id must be the tenant in the path, or left out.")
    dataset = fields.text("dataset", required=True)
    if dataset is not None and not is_dataset_name(dataset):
        fields.error(
            ErrorKind.INVALID_DATASET,
            "dataset",
            "dataset must be a lowercase letter, then up to 62 lowercase letters, digits or underscores.",
        )
    raw_columns = fields.items("columns", required=True)
    if raw_columns == []:
        fields.error(ErrorKind.NO_COLUMNS, "columns", "columns must list at least one column.")
    parsed = [_parse_column(raw, index, errors) for index, raw in enumerate(raw_columns or ())]
    errors += _cross_check((index, column) for index, column in enumerate(parsed) if column is not None)
    if errors or dataset is None:
        raise InvalidDesign(errors)
    return Suggestion(dataset, tuple(column for column in parsed if column is not None))


def _parse_override(raw: object, index: int, errors: list[DesignError]) -> Override | None:
    """One entry of an approval's `columns`: a source_name, then any of the column's fields."""
    path: JsonPath = ("columns", index)
    if not isinstance(raw, dict):
        errors.append(DesignError(ErrorKind.WRONG_TYPE, path, f"columns[{index}] must be an object."))
        return None
    before = len(errors)
    fields = Fields(raw, path, errors, _label(None, index))
    source_name = fields.text("source_name", required=True)
    if source_name is not None:
        fields.label, fields.column = _label(source_name, index), source_name
    override = Override(
        source_name or "",
        meaning=fields.choice("meaning", Meaning, ErrorKind.UNKNOWN_MEANING),
        type=fields.choice("type", ColumnType, ErrorKind.UNKNOWN_TYPE),
        format=fields.text("format"),
        can_be_empty=fields.flag("can_be_empty"),
        part_of_id=fields.flag("part_of_id"),
        empty_values=fields.texts("empty_values"),
    )
    return None if len(errors) > before else override


def parse_approval(body: object) -> Approval:
    """openapi.yaml Approval: an optional approved_by and an optional list of column overrides, each naming the
    column by source_name. Raises InvalidDesign with every error found."""
    if not isinstance(body, dict):
        raise InvalidDesign([DesignError(ErrorKind.WRONG_TYPE, (), "The body must be a JSON object.")])
    errors: list[DesignError] = []
    fields = Fields(body, (), errors)
    approved_by = fields.text("approved_by")
    raw_columns = fields.items("columns")
    overrides = [_parse_override(raw, index, errors) for index, raw in enumerate(raw_columns or ())]
    if errors:
        raise InvalidDesign(errors)
    return Approval(approved_by, tuple(override for override in overrides if override is not None))


_T = TypeVar("_T")


def _given(value: _T | None, current: _T) -> _T:
    return current if value is None else value


def _merge(column: Column, override: Override) -> Column:
    return replace(
        column,
        meaning=_given(override.meaning, column.meaning),
        type=_given(override.type, column.type),
        format=_given(override.format, column.format),
        can_be_empty=_given(override.can_be_empty, column.can_be_empty),
        part_of_id=_given(override.part_of_id, column.part_of_id),
        empty_values=_given(override.empty_values, column.empty_values),
    )


def apply_overrides(columns: Sequence[Column], overrides: Sequence[Override]) -> tuple[Column, ...]:
    """openapi.yaml approve: "Column overrides are merged into the suggestion by source_name; only the fields given
    change."

    An override naming no suggested column is a 422, and so is a column named twice (A29). The merged design must
    still be valid: a type changed to date needs a format, and meanings stay unique. Its errors locate the column in
    the merged design (("columns", i, field)) and name it.
    """
    position = {column.source_name: index for index, column in enumerate(columns)}
    merged = list(columns)
    errors: list[DesignError] = []
    named: set[str] = set()
    for index, override in enumerate(overrides):
        label, path = _label(override.source_name, index), ("columns", index, "source_name")
        if override.source_name in named:
            message = f"{label}: this approval already overrides that column; merge the two entries."
            errors.append(DesignError(ErrorKind.DUPLICATE_OVERRIDE, path, message, override.source_name))
        elif override.source_name not in position:
            message = f"{label}: the suggestion has no column with this source_name."
            errors.append(DesignError(ErrorKind.UNKNOWN_SOURCE_NAME, path, message))
        else:
            merged[position[override.source_name]] = _merge(merged[position[override.source_name]], override)
        named.add(override.source_name)
    if errors:
        raise InvalidDesign(errors)
    errors = validate_columns(merged)
    if errors:
        raise InvalidDesign(errors)
    return tuple(merged)
