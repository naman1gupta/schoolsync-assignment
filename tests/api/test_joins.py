"""POST /joins/check through HTTP: the definitions (A41), typed matching, versions, the log line, and every 422, 404 and
409 in the order the service gives them. Every response is also checked against openapi.yaml by the contract client.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.api.conftest import GV, SR, build, col, key_headers, problem, save_version

Key = str | None


@pytest.fixture
def table(client: TestClient, make_dataset: Callable[..., str]) -> Callable[..., tuple[str, int]]:
    """A dataset with a row-number ID and a join column Key (meaning student_id), saved and, unless told otherwise,
    built. A None key leaves the value out, so it is empty."""

    def make(keys: list[Key], typ: str = "text", *, built: bool = True, tenant: str = GV) -> tuple[str, int]:
        rows = [{"N": str(n)} | ({} if key is None else {"Key": key}) for n, key in enumerate(keys, 1)]
        dataset = make_dataset(rows, tenant)
        version = save_version(
            client, dataset, [col("N", "other", pid=True), col("Key", "student_id", typ, True)], tenant
        )
        if built:
            build(client, dataset, version, tenant)
        return dataset, version

    return make


def side(dataset: str, column: str = "student_id", version: object = None, **more: Any) -> dict[str, Any]:
    return {"dataset": dataset, "column": column, **({} if version is None else {"version": version}), **more}


def join(client: TestClient, left: object, right: object, tenant: str = GV) -> Any:
    return client.post(
        f"/v1/tenants/{tenant}/joins/check", json={"left": left, "right": right}, headers=key_headers(tenant)
    )


def ok(client: TestClient, left: tuple[str, int] | dict[str, Any], right: tuple[str, int] | dict[str, Any]) -> dict:
    sides = [s if isinstance(s, dict) else side(s[0]) for s in (left, right)]
    response = join(client, sides[0], sides[1])
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


# -- the definitions --------------------------------------------------------------------------------------------


def test_the_result_has_exactly_the_contracts_keys(client: TestClient, table: Callable[..., tuple[str, int]]) -> None:
    result = ok(client, table(["1", "2"]), table(["1", "2"]))
    assert result == {
        "left_rows": 2,
        "right_rows": 2,
        "left_unique": True,
        "right_unique": True,
        "match_rate": 1.0,
        "kind": "one_to_one",
        "double_counts": False,
        "decision": "safe",
    }


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        pytest.param(["1", "2"], ["1", "2"], ("one_to_one", True, True, False, "safe"), id="one_to_one"),
        pytest.param(["1", "1", "2"], ["1", "2"], ("many_to_one", False, True, False, "safe"), id="many_to_one"),
        pytest.param(["1", "2"], ["1", "1", "2"], ("one_to_many", True, False, True, "unsafe"), id="one_to_many"),
        pytest.param(["1", "1"], ["1", "1"], ("many_to_many", False, False, True, "unsafe"), id="many_to_many"),
    ],
)
def test_every_kind(
    client: TestClient,
    table: Callable[..., tuple[str, int]],
    left: list[Key],
    right: list[Key],
    expected: tuple[str, bool, bool, bool, str],
) -> None:
    result = ok(client, table(left), table(right))
    assert (
        result["kind"],
        result["left_unique"],
        result["right_unique"],
        result["double_counts"],
        result["decision"],
    ) == expected


def test_exactly_95_percent_is_safe_and_just_below_is_not(
    client: TestClient, table: Callable[..., tuple[str, int]]
) -> None:
    students = table([str(n) for n in range(1, 19 + 1)])
    exactly = ok(client, table([str(n) for n in range(1, 20 + 1)]), students)  # 19 of 20 left rows match
    below = ok(client, table([str(n) for n in range(1, 18 + 1)] + ["99"]), students)  # 18 of 19

    assert (exactly["match_rate"], exactly["decision"]) == (0.95, "safe")
    assert (below["match_rate"], below["decision"]) == (18 / 19, "unsafe")


def test_match_rate_is_zero_when_no_left_value_is_non_empty(
    client: TestClient, table: Callable[..., tuple[str, int]]
) -> None:
    result = ok(client, table([None, "  ", None]), table(["1"]))
    assert result == result | {"left_rows": 3, "left_unique": True, "match_rate": 0.0, "decision": "unsafe"}


def test_empty_values_never_match_but_are_rows(client: TestClient, table: Callable[..., tuple[str, int]]) -> None:
    result = ok(client, table([None, "", "1", None]), table([None, " ", "1"]))
    assert result == {
        "left_rows": 4,
        "right_rows": 3,
        "left_unique": True,  # two empty values are not a repeated value
        "right_unique": True,
        "match_rate": 1.0,  # the one non-empty left value matches; empties are left out, not unmatched
        "kind": "one_to_one",
        "double_counts": False,
        "decision": "safe",
    }


def test_integers_match_as_numbers(client: TestClient, table: Callable[..., tuple[str, int]]) -> None:
    result = ok(client, table(["007", "+8"], "integer"), table(["7", "8"], "integer"))
    assert (result["match_rate"], result["decision"]) == (1.0, "safe")


def test_text_matches_exactly_after_trimming(client: TestClient, table: Callable[..., tuple[str, int]]) -> None:
    assert ok(client, table(["A"]), table(["a"]))["match_rate"] == 0.0
    assert ok(client, table([" A\t"]), table(["A"]))["match_rate"] == 1.0  # values were trimmed when loaded


def test_a_matched_repeated_right_value_double_counts(
    client: TestClient, table: Callable[..., tuple[str, int]]
) -> None:
    result = ok(client, table(["1", "2"]), table(["1", "1", "2"]))
    assert (result["right_unique"], result["double_counts"], result["decision"]) == (False, True, "unsafe")


def test_an_unmatched_repeated_right_value_does_not_double_count(
    client: TestClient, table: Callable[..., tuple[str, int]]
) -> None:
    result = ok(client, table(["1", "2"]), table(["1", "2", "9", "9"]))
    assert result == result | {"right_unique": False, "double_counts": False, "kind": "one_to_many", "decision": "safe"}


# -- versions and self-joins ------------------------------------------------------------------------------------


def test_explicit_versions_pin_each_side(
    client: TestClient, make_dataset: Callable[..., str], table: Callable[..., tuple[str, int]]
) -> None:
    """v1 reads Key as text, v2 as an integer: "007" and "7" match only as integers."""
    datasets = []
    for key in ("007", "7"):
        dataset = make_dataset([{"N": "1", "Key": key}])
        for typ in ("text", "integer"):
            version = save_version(client, dataset, [col("N", "other", pid=True), col("Key", "student_id", typ)])
            build(client, dataset, version)
        datasets.append(dataset)
    left, right = datasets

    assert ok(client, side(left, version=1), side(right, version=1))["match_rate"] == 0.0
    assert ok(client, side(left, version=2), side(right, version=2))["match_rate"] == 1.0
    assert ok(client, side(left), side(right))["match_rate"] == 1.0  # the default: the highest built version
    problem(join(client, side(left, version=1), side(right, version=2)), 422, "invalid_join")  # text vs integer


def test_a_self_join_works(client: TestClient, table: Callable[..., tuple[str, int]]) -> None:
    dataset, version = table(["1", "1", "2"])
    result = ok(client, side(dataset, version=version), side(dataset))
    assert result == {
        "left_rows": 3,
        "right_rows": 3,
        "left_unique": False,
        "right_unique": False,
        "match_rate": 1.0,
        "kind": "many_to_many",
        "double_counts": True,
        "decision": "unsafe",
    }


def test_a_version_written_with_a_point_or_null_is_read_as_given(
    client: TestClient, table: Callable[..., tuple[str, int]]
) -> None:
    """3.0 is an integer (A36); null means left out, so the default version (A41)."""
    left, right = table(["1"]), table(["1"])
    assert ok(client, side(left[0], version=float(left[1])), side(right[0], version=None))["match_rate"] == 1.0
    response = join(client, {"dataset": left[0], "column": "student_id", "version": None}, side(right[0]))
    assert response.status_code == 200, response.text


def test_one_log_line_carries_counts_and_no_values(
    client: TestClient, table: Callable[..., tuple[str, int]], logs: Callable[[], list[dict[str, Any]]]
) -> None:
    left, right = table(["1", "2", "3", "4"]), table(["1", "1", "2", "9", "9"])

    result = ok(client, left, right)

    lines = [line for line in logs() if line["message"] == "join checked"]
    assert len(lines) == 1
    assert (
        lines[0]
        | {
            "left": {"dataset": left[0], "version": left[1], "column": "student_id"},
            "right": {"dataset": right[0], "version": right[1], "column": "student_id"},
            "left_rows": 4,
            "right_rows": 5,
            "left_values": 4,
            "matched": 2,
            "match_rate": 0.5,
            "double_counts": True,
            "decision": "unsafe",
            "repeated_right_matched": 1,  # 9 repeats too, but no left row matches it
            "unmatched_left": 2,
        }
        == lines[0]
    )
    assert "repeated_right_matched" not in result
    assert not {"1", "2", "3", "4", "9"} & {str(v) for v in lines[0].values() if isinstance(v, (str, list))}


# -- errors, in the order the service answers them ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "paths"),
    [
        pytest.param({"right": {}}, ["body.left", "body.right.dataset", "body.right.column"], id="missing fields"),
        pytest.param({"left": [], "right": "x"}, ["body.left", "body.right"], id="sides not objects"),
        pytest.param([1], ["body"], id="not an object"),
    ],
)
def test_a_body_of_the_wrong_shape_is_422(client: TestClient, body: object, paths: list[str]) -> None:
    response = client.post(f"/v1/tenants/{GV}/joins/check", json=body, headers=key_headers(GV))
    assert [error["path"] for error in problem(response, 422, "invalid_request")["errors"]] == paths


@pytest.mark.parametrize("version", [True, "3", 3.5])
@pytest.mark.parametrize("which", ["left", "right"])
def test_a_version_that_is_not_an_integer_is_422(client: TestClient, version: object, which: str) -> None:
    sides = {"left": side("nothing_here"), "right": side("nothing_here")}
    sides[which]["version"] = version
    body = problem(join(client, sides["left"], sides["right"]), 422, "invalid_request")
    assert [error["path"] for error in body["errors"]] == [f"body.{which}.version"]


def test_an_unknown_meaning_is_422(client: TestClient) -> None:
    body = problem(join(client, side("nothing_here", "roll_number"), side("nothing_here")), 422, "invalid_request")
    assert [error["path"] for error in body["errors"]] == ["body.left.column"]


def test_a_column_not_in_the_version_is_422_naming_the_side(
    client: TestClient, table: Callable[..., tuple[str, int]]
) -> None:
    left, right = table(["1"]), table(["1"])
    body = problem(join(client, side(left[0], "house"), side(right[0])), 422, "invalid_join")
    assert [error["path"] for error in body["errors"]] == ["body.left.column"]
    assert body["detail"].startswith(
        f"left: version {left[1]} of dataset {left[0]!r} has no column with meaning 'house'"
    )
    assert "other, student_id" in body["detail"]


def test_columns_of_different_types_are_422(client: TestClient, table: Callable[..., tuple[str, int]]) -> None:
    left, right = table(["1"], "integer"), table(["1"], "decimal")
    body = problem(join(client, side(left[0]), side(right[0])), 422, "invalid_join")
    assert "left 'student_id' of version 1 of dataset" in body["detail"]
    assert "is integer, right 'student_id'" in body["detail"]
    assert "is decimal" in body["detail"]


def test_an_unknown_dataset_or_version_is_404_naming_the_side(
    client: TestClient, table: Callable[..., tuple[str, int]]
) -> None:
    known = table(["1"])
    unknown_dataset = problem(join(client, side("nothing_here"), side(known[0])), 404, "not_found")
    unknown_version = problem(join(client, side(known[0]), side(known[0], version=99)), 404, "not_found")
    assert unknown_dataset["detail"].startswith("left: there are no raw rows and no saved versions for dataset")
    assert unknown_version["detail"].startswith(f"right: dataset {known[0]!r} has no version 99.")
    for name in ("Not-A-Name", "x'; DROP TABLE raw_records; --", ""):
        problem(join(client, side(known[0]), side(name)), 404, "not_found")


def test_another_tenants_dataset_is_the_same_404(client: TestClient, table: Callable[..., tuple[str, int]]) -> None:
    theirs = table(["1"], tenant=SR)
    mine = table(["1"])
    other = problem(join(client, side(mine[0]), side(theirs[0])), 404, "not_found")
    missing = problem(join(client, side(mine[0]), side("nothing_here")), 404, "not_found")
    assert other["detail"] == missing["detail"].replace("'nothing_here'", repr(theirs[0]))
    assert join(client, side(theirs[0]), side(theirs[0]), tenant=SR).status_code == 200


def test_an_unbuilt_side_is_409_with_or_without_a_version(
    client: TestClient, table: Callable[..., tuple[str, int]], make_dataset: Callable[..., str]
) -> None:
    built, unbuilt = table(["1"]), table(["1"], built=False)
    named = problem(join(client, side(built[0]), side(unbuilt[0], version=unbuilt[1])), 409, "not_built")
    default = problem(join(client, side(unbuilt[0]), side(built[0])), 409, "not_built")
    raw_only = make_dataset([{"N": "1", "Key": "1"}])  # raw rows, no version saved
    problem(join(client, side(built[0]), side(raw_only)), 409, "not_built")
    assert named["detail"].startswith(f"right: version {unbuilt[1]} of dataset {unbuilt[0]!r} has no completed build")
    assert default["detail"].startswith(f"left: dataset {unbuilt[0]!r} has no completed build")


def test_the_order_is_shape_then_404_then_422_then_409(
    client: TestClient, table: Callable[..., tuple[str, int]]
) -> None:
    built, unbuilt = table(["1"]), table(["1"], "integer", built=False)
    # a bad body beats an unknown dataset
    problem(join(client, side("nothing_here", version=True), side("nothing_here")), 422, "invalid_request")
    # an unknown dataset beats a missing column, whichever side has it
    problem(join(client, side(built[0], "house"), side("nothing_here")), 404, "not_found")
    # a missing column beats an unbuilt side: it can never succeed, while the other only needs a build
    problem(join(client, side(unbuilt[0], "house", version=unbuilt[1]), side(built[0])), 422, "invalid_join")
    # so do different types, read from the unbuilt side's saved design
    problem(join(client, side(unbuilt[0], version=unbuilt[1]), side(built[0])), 422, "invalid_join")
    # and with everything else right, the unbuilt side is a 409
    problem(join(client, side(built[0]), side(table(["1"], built=False)[0], version=1)), 409, "not_built")
