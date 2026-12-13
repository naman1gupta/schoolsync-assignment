"""GET .../datasets/{dataset}/versions: 404 only with neither raw rows nor versions; oldest first (A28, O4)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

import psycopg
from fastapi.testclient import TestClient

from tests.api.conftest import GV, SR, key_headers, problem


def versions_url(tenant: str, dataset: str) -> str:
    return f"/v1/tenants/{tenant}/datasets/{dataset}/versions"


def test_unknown_dataset_is_404(client: TestClient) -> None:
    body = problem(client.get(versions_url(GV, "no_such_dataset"), headers=key_headers(GV)), 404, "not_found")
    assert "no_such_dataset" in body["detail"]


def test_a_dataset_with_raw_rows_but_no_versions_lists_nothing(
    client: TestClient, make_dataset: Callable[..., str]
) -> None:
    dataset = make_dataset([{"Code": "A1"}])

    response = client.get(versions_url(GV, dataset), headers=key_headers(GV))

    assert response.status_code == 200
    assert response.json() == {"dataset": dataset, "versions": []}


def test_each_group_sees_only_its_own_datasets(client: TestClient) -> None:
    """Sunrise has a students dataset too; Green Valley's key can't reach it, and vice versa."""
    assert client.get(versions_url(SR, "students"), headers=key_headers(SR)).status_code == 200
    problem(client.get(versions_url(SR, "students"), headers=key_headers(GV)), 404, "not_found")


def test_list_is_oldest_first_and_kept_without_raw_rows(client: TestClient, api_db: str) -> None:
    """Versions saved out of order come back 1, 2, 3; the dataset has no raw rows, yet its history is listed."""
    with psycopg.connect(api_db, autocommit=True) as conn:
        row = conn.execute(
            "INSERT INTO datasets (tenant_id, name) VALUES (%s, 'archived_marks') RETURNING dataset_id", (GV,)
        ).fetchone()
        assert row is not None
        for version, change in ((2, "column_added"), (1, "first_version"), (3, "type_widened")):
            conn.execute(
                "INSERT INTO schema_versions (tenant_id, dataset_id, version, change_type, columns, design_hash)"
                " VALUES (%s, %s, %s, %s, '[]'::jsonb, 'h')",
                (GV, row[0], version, change),
            )

    response = client.get(versions_url(GV, "archived_marks"), headers=key_headers(GV))
    assert response.status_code == 200
    body = response.json()
    assert [(v["version"], v["change_type"]) for v in body["versions"]] == [
        (1, "first_version"),
        (2, "column_added"),
        (3, "type_widened"),
    ]
    assert all(datetime.fromisoformat(v["created_at"]).tzinfo is not None for v in body["versions"])

    problem(client.get(versions_url(SR, "archived_marks"), headers=key_headers(SR)), 404, "not_found")


def raw_count(url: str) -> int:
    with psycopg.connect(url, autocommit=True) as conn:
        row = conn.execute("SELECT count(*) FROM raw_records").fetchone()
    assert row is not None
    return int(row[0])


def test_a_hostile_dataset_name_is_only_a_value(client: TestClient, api_db: str) -> None:
    hostile = "students'; DROP TABLE raw_records; --"
    before = raw_count(api_db)

    problem(client.get(versions_url(GV, hostile), headers=key_headers(GV)), 404, "not_found")

    assert raw_count(api_db) == before > 0
