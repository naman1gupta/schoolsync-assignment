"""One JSON access line per request, with request id and school group; API keys never logged (E7, A23)."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from app.logging import JsonFormatter
from tests.api.conftest import GV, KEYS, SR, key_headers, problem
from tests.logcheck import Capture

VERSIONS = "/v1/tenants/green_valley/datasets/students/versions"


def access_lines(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [line for line in lines if line["logger"] == "schoolsync.access"]


def test_x_request_id_is_echoed(client: TestClient) -> None:
    response = client.get(VERSIONS, headers=key_headers(GV, **{"X-Request-ID": "trace-1.2_3:4"}))
    assert response.headers["x-request-id"] == "trace-1.2_3:4"

    response = client.get(VERSIONS, headers={"X-Request-ID": "trace-401"})  # no key: a problem body
    assert problem(response, 401, "unauthorized")["request_id"] == "trace-401"


def test_an_unsafe_x_request_id_is_replaced(client: TestClient) -> None:
    for unsafe in ("has space", "x" * 129, "semi;colon"):
        response = client.get("/healthz", headers={"X-Request-ID": unsafe})
        assert re.fullmatch(r"[0-9a-f]{32}", response.headers["x-request-id"])


def test_a_request_id_is_generated_when_none_is_sent(client: TestClient) -> None:
    first = client.get("/healthz").headers["x-request-id"]
    second = client.get("/healthz").headers["x-request-id"]
    assert re.fullmatch(r"[0-9a-f]{32}", first)
    assert first != second


def test_one_json_line_per_request_with_request_id_and_tenant(
    client: TestClient, logs: Callable[[], list[dict[str, Any]]]
) -> None:
    client.get(VERSIONS, headers=key_headers(GV, **{"X-Request-ID": "trace-access"}))

    lines = [line for line in access_lines(logs()) if line["request_id"] == "trace-access"]
    assert len(lines) == 1
    line = lines[0]
    assert line["tenant"] == GV
    assert (line["method"], line["path"], line["status"]) == ("GET", VERSIONS, 200)
    assert isinstance(line["duration_ms"], float | int)
    assert line["duration_ms"] >= 0


def test_the_access_line_names_the_asking_group_even_on_a_404(
    client: TestClient, logs: Callable[[], list[dict[str, Any]]]
) -> None:
    client.get("/v1/tenants/sunrise/datasets/students/versions", headers=key_headers(GV, **{"X-Request-ID": "t-404"}))
    client.get(VERSIONS, headers={"X-Request-ID": "t-401"})

    by_id = {line["request_id"]: line for line in access_lines(logs())}
    assert (by_id["t-404"]["status"], by_id["t-404"]["tenant"]) == (404, GV)
    assert (by_id["t-401"]["status"], by_id["t-401"]["tenant"]) == (401, None)


def test_api_key_is_never_logged(client: TestClient, logs: Callable[[], list[dict[str, Any]]]) -> None:
    unknown_key = "sk-unknown-SECRET-0042"
    client.get(VERSIONS, headers=key_headers(GV))
    client.get(VERSIONS, headers={"X-Api-Key": unknown_key})
    client.get("/v1/tenants/sunrise/datasets/students/versions", headers=key_headers(GV))
    client.get("/v1/tenants/sunrise/datasets/students/versions", headers=key_headers(SR))

    written = repr(logs())
    assert len(access_lines(logs())) == 4
    for secret in (KEYS[GV], KEYS[SR], unknown_key):
        assert secret not in written


def test_the_app_logs_everything_through_the_json_formatter(client: TestClient) -> None:
    handlers = [h for h in logging.getLogger().handlers if isinstance(h.formatter, JsonFormatter)]
    assert handlers, "create_app should install the JSON handler"
    assert logging.getLogger("uvicorn.access").disabled


def test_the_session_wide_log_check_sees_every_request(client: TestClient, session_logs: Capture) -> None:
    """tests/logcheck.py checks the whole session's lines when it ends; this proves the requests are among them."""
    before = len(session_logs.lines)
    client.get(VERSIONS, headers=key_headers(GV, **{"X-Request-ID": "session-check"}))

    new = [json.loads(line) for line in session_logs.lines[before:]]
    assert [(e["tenant"], e["status"]) for e in new if e["request_id"] == "session-check" and "status" in e] == [
        (GV, 200)
    ]
