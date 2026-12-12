"""Problem documents: the four RFC 9457 members, plus request_id, plus extensions that can't override them; and one
registry of codes (app/api/problem_codes.py) that every Problem raised in app/ uses."""

from __future__ import annotations

import ast
import functools
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass

import pytest

from app.api.errors import PROBLEM_MEDIA_TYPE, Problem, not_found, problem_body, unauthorized
from app.api.problem_codes import PROBLEM_CODES
from app.config import ROOT
from app.logging import request_id_var
from app.services.errors import ServiceError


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
        response = Problem("database_unavailable", headers={"Retry-After": "5"}).response()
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


# -- the registry -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("code", PROBLEM_CODES)
def test_every_registered_code_has_a_title_and_a_next_step(code: str) -> None:
    entry = PROBLEM_CODES[code]

    assert re.fullmatch(r"[a-z][a-z_]*", entry.code)
    assert entry.title.strip()
    assert entry.next_step.strip()
    assert entry.next_step.endswith(".")
    assert entry.status is None or 400 <= entry.status <= 599


def test_status_and_title_come_from_the_registry() -> None:
    problem = Problem("not_built", "Build version 2 first.")

    assert (problem.status, problem.title, problem.detail) == (409, "Not built", "Build version 2 first.")


@pytest.mark.parametrize("detail", [None, ""])
def test_a_problem_without_a_detail_says_the_codes_next_step(detail: str | None) -> None:
    assert Problem("invalid_cursor", detail).detail == PROBLEM_CODES["invalid_cursor"].next_step


def test_an_unregistered_code_is_refused() -> None:
    with pytest.raises(KeyError):
        Problem("made_up")


def test_a_service_error_becomes_the_same_problem() -> None:
    """Services raise ServiceError and know nothing of HTTP; the API keeps its code, detail, headers and members."""
    error = ServiceError("activation_timeout", "Retry in a few seconds.", headers={"Retry-After": "5"}, extra={"n": 1})

    problem = Problem.from_service(error)

    assert (problem.status, problem.code, problem.detail) == (503, "activation_timeout", "Retry in a few seconds.")
    assert (problem.headers, problem.extra) == ({"Retry-After": "5"}, {"n": 1})
    assert Problem.from_service(ServiceError("not_found")).detail == PROBLEM_CODES["not_found"].next_step


def test_only_http_error_takes_a_status() -> None:
    assert Problem("http_error", status=400).status == 400
    with pytest.raises(ValueError, match="status"):
        Problem("http_error")
    with pytest.raises(ValueError, match="status"):
        Problem("not_found", status=410)


# -- every Problem raised in app/ ---------------------------------------------------------------------------------

Function = ast.FunctionDef | ast.AsyncFunctionDef


@dataclass(frozen=True)
class Site:
    path: str
    line: int
    call: ast.Call
    function: Function | None


@functools.cache
def _app_calls() -> tuple[tuple[str, str, ast.Call, Function | None], ...]:
    """(called name, path, call, innermost function or None) for every call in app/, parsed once."""
    found = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
            around: ast.AST = node
            while around in parents and not isinstance(around, ast.FunctionDef | ast.AsyncFunctionDef):
                around = parents[around]
            function = around if isinstance(around, ast.FunctionDef | ast.AsyncFunctionDef) else None
            found.append((called, str(path.relative_to(ROOT)), node, function))
    return tuple(found)


def _calls(name: str) -> Iterator[Site]:
    """Every call of `name` (as a plain name or an attribute) in app/, with the function it sits in."""
    for called, path, call, function in _app_calls():
        if called == name:
            yield Site(path, call.lineno, call, function)


def _argument(call: ast.Call, position: int, keyword: str) -> ast.expr | None:
    if len(call.args) > position:
        return call.args[position]
    return next((item.value for item in call.keywords if item.arg == keyword), None)


def _codes(argument: ast.expr | None, site: Site, depth: int = 0) -> Iterator[tuple[str, str]]:
    """(code, where) for every code `argument` can be: a literal, or a parameter of the function it sits in, followed to
    that function's callers (three levels at most). A code the guard can't follow comes back as ("", where)."""
    where = f"{site.path}:{site.line}"
    if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
        yield argument.value, where
        return
    function = site.function
    if not isinstance(argument, ast.Name) or function is None or depth == 3:
        yield "", where
        return
    parameters = [parameter.arg for parameter in [*function.args.posonlyargs, *function.args.args]]
    if argument.id not in parameters:
        yield "", where
        return
    callers = list(_calls(function.name))
    if not callers:
        yield "", where
    for caller in callers:
        yield from _codes(_argument(caller.call, parameters.index(argument.id), argument.id), caller, depth + 1)


RAISERS = ("Problem", "ServiceError")
"""The web layer raises Problem; services raise ServiceError (app/services/errors.py), which the API maps to one."""


def _raise_sites() -> Iterator[Site]:
    for name in RAISERS:
        yield from _calls(name)


def _raised() -> list[tuple[str, str]]:
    return [found for site in _raise_sites() for found in _codes(_argument(site.call, 0, "code"), site)]


def test_every_problem_raised_in_app_uses_a_registered_code() -> None:
    raised = _raised()

    assert len(raised) > 20  # not vacuous: it finds the raise sites (helpers followed to their callers)
    assert [where for code, where in raised if code not in PROBLEM_CODES] == []


def test_every_registered_code_is_raised_somewhere() -> None:
    assert set(PROBLEM_CODES) - {code for code, _ in _raised()} == set()


def test_every_literal_detail_is_a_sentence() -> None:
    """A detail written at the raise site is not empty and ends a sentence. (A detail the AST can't read, or none at
    all, falls back to the code's next step at runtime: test_a_problem_without_a_detail_says_the_codes_next_step.)"""
    bad = []
    for site in _raise_sites():
        detail = _argument(site.call, 1, "detail")
        if isinstance(detail, ast.Constant) and not (isinstance(detail.value, str) and detail.value.strip()):
            bad.append(f"{site.path}:{site.line}")
        last = detail.values[-1] if isinstance(detail, ast.JoinedStr) and detail.values else detail
        if isinstance(last, ast.Constant) and isinstance(last.value, str) and not last.value.rstrip().endswith("."):
            bad.append(f"{site.path}:{site.line}")

    assert bad == []


def test_the_api_notes_list_exactly_the_registered_codes() -> None:
    notes = (ROOT / "docs" / "api-notes.md").read_text(encoding="utf-8")
    listed = [
        [cell.strip() for cell in line.strip().strip("|").split("|")]
        for line in notes.splitlines()
        if line.startswith("| `")
    ]
    expected = [
        [f"`{e.code}`", str(e.status) if e.status is not None else "as raised", e.title, e.next_step]
        for e in PROBLEM_CODES.values()
    ]

    assert listed == expected, "regenerate the table in docs/api-notes.md section 14 from app/api/problem_codes.py"
