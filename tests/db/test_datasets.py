"""The datasets registry: a dataset's name is found only under its own tenant."""

from __future__ import annotations

import psycopg

from app.db import datasets


def test_a_dataset_name_is_found_only_under_its_own_tenant(conn: psycopg.Connection) -> None:
    dataset_id = datasets.get_or_create(conn, "green_valley", "students")

    assert datasets.name_of(conn, "green_valley", dataset_id) == "students"
    assert datasets.name_of(conn, "sunrise", dataset_id) is None
    assert datasets.name_of(conn, "green_valley", dataset_id + 1000) is None
