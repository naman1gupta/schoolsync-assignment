"""Fixtures shared by tests/api and tests/db: the session-wide log check (tests/logcheck.py) and per-test log lines."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from app.logging import JsonFormatter
from tests.logcheck import Capture, secrets, violations


@pytest.fixture(scope="session")
def session_logs() -> Iterator[Capture]:
    """Every log line of the session from the first test that asks for it; checked when the session ends. tests/api
    and tests/db ask for it in every test (an autouse fixture in their conftest), so it is set up before their apps
    and workers start and checked after they stop."""
    capture = Capture()
    root = logging.getLogger()
    previous = root.level
    root.addHandler(capture)
    root.setLevel(logging.INFO)
    try:
        yield capture
    finally:
        root.removeHandler(capture)
        root.setLevel(previous)
    broken = violations(capture.lines, secrets())
    if broken:
        shown = "\n".join(broken[:20])
        pytest.fail(f"{len(broken)} broken log guarantees in {len(capture.lines)} lines:\n{shown}", pytrace=False)


@pytest.fixture
def logs() -> Iterator[Callable[[], list[dict[str, Any]]]]:
    """Every log line written during the test, each parsed as JSON (so a line that isn't JSON fails the test)."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    previous_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    try:
        yield lambda: [json.loads(line) for line in stream.getvalue().splitlines()]
    finally:
        root.removeHandler(handler)
        root.setLevel(previous_level)
