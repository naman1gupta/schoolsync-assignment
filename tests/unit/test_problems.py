"""Problem documents: the four RFC 9457 members, plus request_id, plus extensions that can't override them."""

from __future__ import annotations

import json

from app.api.errors import PROBLEM_MEDIA_TYPE, Problem, not_found, problem_body, unauthorized
from app.logging import request_id_var


def test_problem_body_has_the_standard_members_and_the_request_id() -> None:
    body = problem_body(409, "not_built", "Not built", "Build version 2 first.", "req-1")

    assert body == {
        "type": "https://schoolsync.dev/problems/not_built",
        "title": "Not built",
        "status": 409,
        "detail": "Build version 2 first.",
        "request_id": "req-1",
    }


def test_extension_members_never_replace_the_standard_ones() -> None:
    body = problem_body(422, "invalid_request", "Invalid", "Fix it.", "req-1", {"type": "spoofed", "errors": []})

    assert body["type"] == "https://schoolsync.dev/problems/invalid_request"
    assert body["errors"] == []


def test_a_problem_response_is_problem_json_with_the_current_request_id() -> None:
    token = request_id_var.set("req-42")
    try:
        response = Problem(503, "database_unavailable", "Down", "Try again.", headers={"Retry-After": "5"}).response()
    finally:
        request_id_var.reset(token)

    assert response.status_code == 503
    assert response.media_type == PROBLEM_MEDIA_TYPE
    assert response.headers["Retry-After"] == "5"
    assert json.loads(bytes(response.body))["request_id"] == "req-42"


def test_401_and_404_say_what_to_do_next() -> None:
    assert "X-Api-Key" in unauthorized().detail
    assert not_found().status == 404
    assert not_found().code == "not_found"
