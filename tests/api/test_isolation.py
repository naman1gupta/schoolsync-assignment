"""Object-level isolation: another school group's real ids and names are as unknown as ids that never existed (R17).

tests/api/test_tenancy.py proves a key can't reach another group's PATH. This module proves the harder half: on its own
path, with its own key, a group that sends another group's real suggestion ids, job ids, dataset names, version
numbers and cursors (in the path, the query, and the joins body's left and right) learns nothing. Every answer is the
404 a truly unknown id or name gets, identical apart from the id or name itself, and no response carries the other
group's column names, file names, values or ids.

Both groups get real objects: a dataset only they have (suggested with failures, approved, built, with rejected rows),
a dataset name both have where only the owner saved and built version 1, and a dataset with raw rows only (the
reference for "a version that doesn't exist"). Each case is also sent by the owner on its own path, which must not be a
404: so the ids really exist, and the 404 is isolation, not a typo.

Every /v1 route of the app must have a case here (test_every_route_has_a_case), so a new endpoint can't skip this.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.domain.cursors import FailuresCursor, RejectedCursor, RowsCursor, encode_cursor
from tests.api.conftest import GV, SR, add_rows, approve, build, col, key_headers, problem, save_version, suggest
from tests.routes import served_routes

T = "/v1/tenants/{tenant}"

ROWS = 2000


@dataclass(frozen=True)
class Owned:
    """One school group's objects."""

    tenant: str
    only: str
    shared: str
    rows_only: str
    suggestion_id: str
    job_id: str
    rows_cursor: str
    shared_rows_cursor: str
    rejected_cursor: str
    failures_cursor: str
    secrets: tuple[str, ...]
    ids: tuple[str, ...]


def first_cursor(client: TestClient, tenant: str, path: str, **params: Any) -> str:
    response = client.get(f"/v1/tenants/{tenant}{path}", params={"limit": 1, **params}, headers=key_headers(tenant))
    assert response.status_code == 200, response.text
    cursor: str = response.json()["next_cursor"]
    assert cursor
    return cursor


def make_objects(client: TestClient, url: str, tenant: str) -> Owned:
    tag = uuid.uuid4().hex[:8]
    only, shared, rows_only = f"iso_only_{tag}", f"iso_shared_{tag}", f"iso_raw_{tag}"
    column, file, value = f"{tenant}_secret_column", f"{tenant}_secret_file.csv", f"{tenant.upper()}-SECRET"
    add_rows(
        url,
        tenant,
        only,
        [
            (file, n, {"ID": f"{value}-{n}", column: "bad" if n <= 2 else "007" if n == 3 else str(n)})
            for n in range(1, ROWS + 1)
        ],
    )
    add_rows(url, tenant, shared, [(file, n, {"ID": f"{value}-S{n}"}) for n in range(1, 4)])
    add_rows(url, tenant, rows_only, [(file, 1, {"ID": f"{value}-R1"})])

    result = suggest(client, only, [col("ID", "student_id", pid=True), col(column, "marks", "integer")], tenant)
    assert result["decision"] == "needs_review", result  # leading_zeros, a judgement check: failures are stored
    approved = approve(client, result["suggestion_id"], tenant=tenant)
    assert (approved.status_code, approved.json()["version"]) == (200, 1), approved.text
    job = build(client, only, 1, tenant)
    assert job["rows_rejected"] == 2, job
    assert save_version(client, shared, [col("ID", "student_id", pid=True)], tenant) == 1
    build(client, shared, 1, tenant)

    return Owned(
        tenant=tenant,
        only=only,
        shared=shared,
        rows_only=rows_only,
        suggestion_id=result["suggestion_id"],
        job_id=job["job_id"],
        rows_cursor=first_cursor(client, tenant, f"/datasets/{only}/rows", version=1),
        shared_rows_cursor=first_cursor(client, tenant, f"/datasets/{shared}/rows", version=1),
        rejected_cursor=first_cursor(client, tenant, f"/datasets/{only}/rejected", version=1),
        failures_cursor=first_cursor(client, tenant, f"/suggestions/{result['suggestion_id']}/failures"),
        secrets=(column, file, value),
        ids=(result["suggestion_id"], job["job_id"]),
    )


@dataclass(frozen=True)
class World:
    groups: dict[str, Owned]

    def pairs(self) -> list[tuple[Owned, Owned]]:
        """(asker, owner): each group asks for the other's objects."""
        return [(self.groups[GV], self.groups[SR]), (self.groups[SR], self.groups[GV])]


@pytest.fixture(scope="module")
def world(client: TestClient, api_db: str) -> World:
    groups = {tenant: make_objects(client, api_db, tenant) for tenant in (GV, SR)}
    for asker, owner in ((groups[GV], groups[SR]), (groups[SR], groups[GV])):
        add_rows(api_db, asker.tenant, owner.shared, [("asker.csv", 1, {"ID": "mine"})])  # the name, not the data
    return World(groups)


# -- probes -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Probe:
    """One request below /v1/tenants/{tenant}. `names` is the id or name it sends, replaced when comparing bodies."""

    method: str
    path: str
    names: str
    params: dict[str, Any] = field(default_factory=dict)
    body: object = None


Pair = tuple[Probe, Probe]
"""(a probe naming the owner's object, the same probe naming something that never existed)."""


def unknown_name() -> str:
    return f"iso_unknown_{uuid.uuid4().hex[:8]}"


def unknown_id() -> str:
    return str(uuid.uuid4())


def suggestions_case(mine: Owned, owner: Owned) -> list[Pair]:
    columns = [col("ID", "student_id")]
    nobody = unknown_name()
    return [
        (
            Probe("POST", "/suggestions", owner.only, body={"dataset": owner.only, "columns": columns}),
            Probe("POST", "/suggestions", nobody, body={"dataset": nobody, "columns": columns}),
        )
    ]


def suggestion_case(suffix: str, body: object = None) -> Callable[[Owned, Owned], list[Pair]]:
    def case(mine: Owned, owner: Owned) -> list[Pair]:
        nobody = unknown_id()
        pairs = [
            (
                Probe(
                    "GET" if body is None else "POST",
                    f"/suggestions/{owner.suggestion_id}{suffix}",
                    owner.suggestion_id,
                    body=body,
                ),
                Probe("GET" if body is None else "POST", f"/suggestions/{nobody}{suffix}", nobody, body=body),
            )
        ]
        if suffix == "/failures":
            theirs = {"cursor": owner.failures_cursor, "check": "type_cast"}
            forged = {"cursor": encode_cursor(FailuresCursor(nobody, 1, 0, "a.csv", 1, 1)), "check": "type_cast"}
            pairs.append(
                (
                    Probe("GET", f"/suggestions/{owner.suggestion_id}/failures", owner.suggestion_id, theirs),
                    Probe("GET", f"/suggestions/{nobody}/failures", nobody, forged),
                )
            )
        return pairs

    return case


def versions_case(mine: Owned, owner: Owned) -> list[Pair]:
    nobody = unknown_name()
    return [
        (
            Probe("GET", f"/datasets/{owner.only}/versions", owner.only),
            Probe("GET", f"/datasets/{nobody}/versions", nobody),
        )
    ]


def version_case(mine: Owned, owner: Owned) -> list[Pair]:
    nobody = unknown_name()
    return [
        (
            Probe("GET", f"/datasets/{owner.only}/versions/1", owner.only),
            Probe("GET", f"/datasets/{nobody}/versions/1", nobody),
        ),
        (  # a name both have: version 1 is the owner's
            Probe("GET", f"/datasets/{owner.shared}/versions/1", owner.shared),
            Probe("GET", f"/datasets/{mine.rows_only}/versions/1", mine.rows_only),
        ),
    ]


def activation_case(action: str) -> Callable[[Owned, Owned], list[Pair]]:
    """Activate or roll back the owner's real version. The owner's own request is a 200 (activate) or a 409 (rollback,
    with nothing below), never a 404; the other group's is the 404 of a version nobody has."""

    def case(mine: Owned, owner: Owned) -> list[Pair]:
        nobody = unknown_name()
        return [
            (
                Probe("POST", f"/datasets/{owner.only}/versions/1/{action}", owner.only),
                Probe("POST", f"/datasets/{nobody}/versions/1/{action}", nobody),
            ),
            (  # a name both have: version 1 is the owner's
                Probe("POST", f"/datasets/{owner.shared}/versions/1/{action}", owner.shared),
                Probe("POST", f"/datasets/{mine.rows_only}/versions/1/{action}", mine.rows_only),
            ),
        ]

    return case


def builds_case(mine: Owned, owner: Owned) -> list[Pair]:
    nobody = unknown_name()
    body = {"version": 1}
    return [
        (
            Probe("POST", f"/datasets/{owner.only}/builds", owner.only, body=body),
            Probe("POST", f"/datasets/{nobody}/builds", nobody, body=body),
        ),
        (
            Probe("POST", f"/datasets/{owner.shared}/builds", owner.shared, body=body),
            Probe("POST", f"/datasets/{mine.rows_only}/builds", mine.rows_only, body=body),
        ),
    ]


def rows_case(mine: Owned, owner: Owned) -> list[Pair]:
    nobody = unknown_name()
    return [
        (
            Probe("GET", f"/datasets/{owner.only}/rows", owner.only),
            Probe("GET", f"/datasets/{nobody}/rows", nobody),
        ),
        (
            Probe("GET", f"/datasets/{owner.only}/rows", owner.only, {"version": 1, "cursor": owner.rows_cursor}),
            Probe(
                "GET",
                f"/datasets/{nobody}/rows",
                nobody,
                {"version": 1, "cursor": encode_cursor(RowsCursor(nobody, 1, "a.csv", 1, 1))},
            ),
        ),
        (
            Probe("GET", f"/datasets/{owner.shared}/rows", owner.shared, {"cursor": owner.shared_rows_cursor}),
            Probe(
                "GET",
                f"/datasets/{mine.rows_only}/rows",
                mine.rows_only,
                {"cursor": encode_cursor(RowsCursor(mine.rows_only, 1, "a.csv", 1, 1))},
            ),
        ),
    ]


def rejected_case(mine: Owned, owner: Owned) -> list[Pair]:
    nobody = unknown_name()
    forged = encode_cursor(RejectedCursor(nobody, 1, "a.csv", 1, 1, None))
    return [
        (
            Probe(
                "GET", f"/datasets/{owner.only}/rejected", owner.only, {"version": 1, "cursor": owner.rejected_cursor}
            ),
            Probe("GET", f"/datasets/{nobody}/rejected", nobody, {"version": 1, "cursor": forged}),
        ),
        (
            Probe("GET", f"/datasets/{owner.shared}/rejected", owner.shared, {"version": 1}),
            Probe("GET", f"/datasets/{mine.rows_only}/rejected", mine.rows_only, {"version": 1}),
        ),
    ]


def jobs_case(mine: Owned, owner: Owned) -> list[Pair]:
    nobody = unknown_id()
    return [(Probe("GET", f"/jobs/{owner.job_id}", owner.job_id), Probe("GET", f"/jobs/{nobody}", nobody))]


def joins_case(mine: Owned, owner: Owned) -> list[Pair]:
    """The other side is the shared name: both groups have it, so only the side naming the owner's object is 404."""

    def side(dataset: str, version: int | None = None) -> dict[str, Any]:
        return {"dataset": dataset, "column": "student_id"} | ({"version": version} if version else {})

    nobody = unknown_name()
    both = side(owner.shared)
    return [
        (
            Probe("POST", "/joins/check", owner.only, body={"left": side(owner.only), "right": both}),
            Probe("POST", "/joins/check", nobody, body={"left": side(nobody), "right": both}),
        ),
        (
            Probe("POST", "/joins/check", owner.only, body={"left": both, "right": side(owner.only, 1)}),
            Probe("POST", "/joins/check", nobody, body={"left": both, "right": side(nobody, 1)}),
        ),
        (
            Probe(
                "POST", "/joins/check", owner.shared, body={"left": side(owner.shared, 1), "right": side(owner.only)}
            ),
            Probe(
                "POST",
                "/joins/check",
                mine.rows_only,
                body={"left": side(mine.rows_only, 1), "right": side(owner.only)},
            ),
        ),
    ]


CASES: dict[tuple[str, str], Callable[[Owned, Owned], list[Pair]]] = {
    ("POST", T + "/suggestions"): suggestions_case,
    ("GET", T + "/suggestions/{suggestion_id}"): suggestion_case(""),
    ("POST", T + "/suggestions/{suggestion_id}/approve"): suggestion_case("/approve", {"approved_by": "tests"}),
    ("GET", T + "/suggestions/{suggestion_id}/failures"): suggestion_case("/failures"),
    ("GET", T + "/datasets/{dataset}/versions"): versions_case,
    ("GET", T + "/datasets/{dataset}/versions/{version}"): version_case,
    ("POST", T + "/datasets/{dataset}/versions/{version}/activate"): activation_case("activate"),
    ("POST", T + "/datasets/{dataset}/versions/{version}/rollback"): activation_case("rollback"),
    ("POST", T + "/datasets/{dataset}/builds"): builds_case,
    ("GET", T + "/datasets/{dataset}/rows"): rows_case,
    ("GET", T + "/datasets/{dataset}/rejected"): rejected_case,
    ("GET", T + "/jobs/{job_id}"): jobs_case,
    ("POST", T + "/joins/check"): joins_case,
}


def send(client: TestClient, tenant: str, probe: Probe) -> Any:
    response = client.request(
        probe.method,
        f"/v1/tenants/{tenant}{probe.path}",
        params=probe.params,
        json=probe.body,
        headers=key_headers(tenant),
    )
    assert response.status_code < 500, response.text
    return response


def comparable(body: dict[str, Any], name: str) -> dict[str, Any]:
    """The body without its request_id, with the id or name it was asked about replaced."""
    return {
        key: value.replace(name, "<id>") if isinstance(value, str) else value
        for key, value in body.items()
        if key != "request_id"
    }


def test_every_route_has_a_case(app: FastAPI) -> None:
    routes = {(method, path) for method, path in served_routes(app) if path.startswith("/v1/")}

    assert routes - CASES.keys() == set(), "a /v1 route has no isolation case: add one to CASES"
    assert CASES.keys() - routes == set(), "a case names a route the app doesn't have"


@pytest.mark.parametrize("route", sorted(CASES), ids=[f"{method} {path[len(T) :]}" for method, path in sorted(CASES)])
def test_another_groups_objects_are_as_unknown_as_none(
    client: TestClient, world: World, route: tuple[str, str]
) -> None:
    for asker, owner in world.pairs():
        for theirs, nothing in CASES[route](asker, owner):
            control = send(client, owner.tenant, theirs)
            assert control.status_code != 404, (owner.tenant, theirs, control.text)  # the owner's object is real

            response = send(client, asker.tenant, theirs)
            body = problem(response, 404, "not_found")
            reference = problem(send(client, asker.tenant, nothing), 404, "not_found")
            assert comparable(body, theirs.names) == comparable(reference, nothing.names)

            text = response.text
            assert not [secret for secret in owner.secrets if secret in text]
            assert not [i for i in owner.ids if i in text and i != theirs.names]
