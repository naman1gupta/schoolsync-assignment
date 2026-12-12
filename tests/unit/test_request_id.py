"""X-Request-ID is kept only when it is short and plain; otherwise a new one is made (assumption A23)."""

from __future__ import annotations

import re

import pytest

from app.api.request_context import sanitize_request_id


@pytest.mark.parametrize("value", ["abc", "a" * 128, "trace-1.2_3:4", "6f1c2a9e0b7d4c3a8e5f1b2c3d4e5f60"])
def test_a_safe_request_id_is_kept(value: str) -> None:
    assert sanitize_request_id(value) == value


@pytest.mark.parametrize(
    "value",
    [None, "", "a" * 129, "has space", "new\nline", "naïve", "semi;colon", "slash/x", '"quoted"', "{json}"],
)
def test_an_unsafe_or_missing_request_id_is_replaced(value: str | None) -> None:
    replaced = sanitize_request_id(value)
    assert replaced != value
    assert re.fullmatch(r"[0-9a-f]{32}", replaced)


def test_generated_request_ids_differ() -> None:
    assert sanitize_request_id(None) != sanitize_request_id(None)
