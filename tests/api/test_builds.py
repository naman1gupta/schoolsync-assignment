"""POST .../builds and GET /jobs/{job_id}, through HTTP, with the app's own worker threads running the builds."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.db import builds as build_sql
from app.services.builds import UNEXPECTED
from tests.api.conftest import GV, SR, build, col, key_headers, problem, save_version, start_build, wait_for_job

JOB_KEYS = {"job_id", "dataset", "version", "status", "rows_received", "rows_loaded", "rows_rejected", "error"}


@pytest.fixture
def built_dataset(client: TestClient, make_dataset: Callable[..., str]) -> tuple[str, int]:
    dataset = make_dataset([{"Roll": "1", "Marks": "10"}, {"Roll": "2", "Marks": "20"}])
    return dataset, save_version(
        client, dataset, [col("Roll", "student_id", pid=True), col("Marks", "marks", "integer")]
    )


def test_a_build_answers_202_at_once_and_its_job_succeeds(client: TestClient, built_dataset: tuple[str, int]) -> None:
    dataset, version = built_dataset

    response = start_build(client, dataset, version)

    assert response.status_code == 202
    assert set(response.json()) == {"job_id"}
    job = wait_for_job(client, response.json()["job_id"])
    assert set(job) == JOB_KEYS
    assert job == {
        "job_id": response.json()["job_id"],
        "dataset": dataset,
        "version": version,
        "status": "succeeded",
        "rows_received": 2,
        "rows_loaded": 2,
        "rows_rejected": 0,
        "error": None,
    }


@pytest.mark.parametrize(
    ("body", "path"),
    [
        pytest.param({}, "body.version", id="no version"),
        pytest.param({"version": None}, "body.version", id="null"),
        pytest.param({"version": "1"}, "body.version", id="a string"),
        pytest.param({"version": 1.5}, "body.version", id="a fraction"),
        pytest.param({"version": True}, "body.version", id="a boolean"),
        pytest.param([1], "body", id="not an object"),
    ],
)
def test_a_build_needs_an_integer_version(
    client: TestClient, built_dataset: tuple[str, int], body: object, path: str
) -> None:
    dataset, _version = built_dataset
    response = client.post(f"/v1/tenants/{GV}/datasets/{dataset}/builds", json=body, headers=key_headers(GV))

    assert [error["path"] for error in problem(response, 422, "invalid_request")["errors"]] == [path]


def test_a_whole_number_written_with_a_point_is_an_integer(client: TestClient, built_dataset: tuple[str, int]) -> None:
    """JSON Schema's integer: 1.0 is one (A36)."""
    dataset, version = built_dataset
    response = client.post(
        f"/v1/tenants/{GV}/datasets/{dataset}/builds", content=f'{{"version": {version}.0}}', headers=key_headers(GV)
    )
    assert response.status_code == 202
    assert wait_for_job(client, response.json()["job_id"])["version"] == version


def test_a_bad_body_is_422_even_for_an_unknown_dataset(client: TestClient) -> None:
    response = client.post(f"/v1/tenants/{GV}/datasets/nothing_here/builds", json={}, headers=key_headers(GV))
    problem(response, 422, "invalid_request")


@pytest.mark.parametrize(
    ("dataset", "version"),
    [
        pytest.param("nothing_here", 1, id="unknown dataset"),
        pytest.param("Not-A-Name", 1, id="a name the contract's pattern refuses"),
        pytest.param(None, 99, id="unknown version"),
        pytest.param(None, 0, id="version 0"),
        pytest.param(None, 2**40, id="a version past int4"),
    ],
)
def test_an_unknown_dataset_or_version_is_404(
    client: TestClient, built_dataset: tuple[str, int], dataset: str | None, version: int
) -> None:
    response = start_build(client, dataset or built_dataset[0], version)
    problem(response, 404, "not_found")


def test_another_tenants_dataset_is_404(client: TestClient, built_dataset: tuple[str, int]) -> None:
    dataset, version = built_dataset
    problem(start_build(client, dataset, version, tenant=SR), 404, "not_found")


def job_404(client: TestClient, job_id: str, tenant: str = GV) -> dict[str, Any]:
    body = problem(client.get(f"/v1/tenants/{tenant}/jobs/{job_id}", headers=key_headers(tenant)), 404, "not_found")
    body.pop("request_id")
    body["detail"] = body["detail"].replace(job_id, "<id>")
    return body


def test_an_unknown_malformed_or_other_tenants_job_is_the_same_404(
    client: TestClient, built_dataset: tuple[str, int]
) -> None:
    dataset, version = built_dataset
    mine = build(client, dataset, version)["job_id"]

    answers = [
        job_404(client, mine, tenant=SR),
        job_404(client, str(uuid.uuid4())),
        job_404(client, "not-a-uuid"),
        job_404(client, "{" + mine + "}"),
        job_404(client, mine.replace("-", "")),
    ]
    assert all(answer == answers[0] for answer in answers)
    assert client.get(f"/v1/tenants/{GV}/jobs/{mine.upper()}", headers=key_headers(GV)).status_code == 200


def test_a_failed_job_says_what_to_do_in_one_sentence(
    client: TestClient, built_dataset: tuple[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    dataset, version = built_dataset

    def broken(*_args: object) -> None:
        raise RuntimeError("database internals")

    monkeypatch.setattr(build_sql, "analyze", broken)
    job = build(client, dataset, version)

    assert job["status"] == "failed"
    assert job["error"] == UNEXPECTED
    assert (job["rows_received"], job["rows_loaded"], job["rows_rejected"]) == (None, None, None)


def test_rebuilding_through_the_api_replaces(client: TestClient, built_dataset: tuple[str, int]) -> None:
    dataset, version = built_dataset
    first, second = build(client, dataset, version), build(client, dataset, version)

    assert first["job_id"] != second["job_id"]
    assert (second["rows_received"], second["rows_loaded"]) == (2, 2)
    rows = client.get(f"/v1/tenants/{GV}/datasets/{dataset}/rows", headers=key_headers(GV)).json()["rows"]
    assert len(rows) == 2
