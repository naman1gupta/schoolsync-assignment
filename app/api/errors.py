"""Every error is application/problem+json (RFC 9457): type, title, status, detail, plus request_id.

- `Problem` is the exception our own code raises. It names a code from app/api/problem_codes.py, which gives its
  status and title; the raise site gives the detail (what happened, and what to do next).
- `install_error_handlers` turns framework errors into problems too: 404 and 405 from routing, 422 from request
  validation (with an `errors` list of field paths), and anything unexpected (a 500 with no trace; the trace goes
  to the log). See assumption A22.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from http import HTTPStatus
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse, Response

from app.api.problem_codes import PROBLEM_CODES
from app.domain.design import InvalidDesign
from app.logging import request_id_var

PROBLEM_TYPE_BASE = "https://schoolsync.dev/problems/"
PROBLEM_MEDIA_TYPE = "application/problem+json"

logger = logging.getLogger("schoolsync.errors")


def problem_body(
    status: int, code: str, title: str, detail: str, request_id: str | None, extra: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """The JSON body of a problem. Extension members in `extra` never replace the five standard ones."""
    body: dict[str, Any] = dict(extra or {})
    body.update(
        {
            "type": PROBLEM_TYPE_BASE + code,
            "title": title,
            "status": status,
            "detail": detail,
            "request_id": request_id,
        }
    )
    return body


class Problem(Exception):  # noqa: N818  (it is the problem document itself, not just an error)
    """An error our code answers with, by registered code. `detail` says what went wrong and what the client can do
    next; left out (or empty) it is the code's next step, so no problem goes out without one. `status` is given only
    for http_error, whose status is the framework's."""

    def __init__(
        self,
        code: str,
        detail: str | None = None,
        *,
        status: int | None = None,
        headers: Mapping[str, str] | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        entry = PROBLEM_CODES[code]
        if (entry.status is None) == (status is None):
            raise ValueError(f"problem {code!r}: pass status if and only if the registry leaves it open")
        self.status: int = entry.status or status or 500
        self.code = code
        self.title = entry.title
        self.detail = detail or entry.next_step
        super().__init__(self.detail)
        self.headers = dict(headers or {})
        self.extra = dict(extra or {})

    def response(self) -> JSONResponse:
        body = problem_body(self.status, self.code, self.title, self.detail, request_id_var.get(), self.extra)
        return JSONResponse(body, status_code=self.status, headers=self.headers, media_type=PROBLEM_MEDIA_TYPE)


# -- problems used in more than one place ------------------------------------------------------------------------


def unauthorized() -> Problem:
    """The same answer for a missing, empty and unknown key."""
    return Problem("unauthorized")


def not_found(detail: str | None = None) -> Problem:
    """A 404. With no detail it is the same body whatever was missing (another tenant's path included)."""
    return Problem("not_found", detail)


def invalid_design(error: InvalidDesign, code: str, what: str) -> Problem:
    """A 422 listing every rule the body breaks, each as {path, message}, the shape FastAPI's own 422s use."""
    errors = [{"path": _field_path(("body", *item.path)), "message": item.message} for item in error.errors]
    rules = "a rule" if len(errors) == 1 else f"{len(errors)} rules"
    return Problem(
        code,
        f"The {what} breaks {rules}. Fix the fields listed in errors and send it again.",
        extra={"errors": errors},
    )


def invalid_cursor(reason: str) -> Problem:
    return Problem(
        "invalid_cursor",
        f"The cursor can't be used here ({reason}). Send the next_cursor of the previous page unchanged, "
        "or leave cursor out to start from the first page.",
    )


def internal_error() -> Problem:
    return Problem("internal_error")


# -- handlers ---------------------------------------------------------------------------------------------------


def _field_path(location: Sequence[Any]) -> str:
    return ".".join(str(part) for part in location)


async def _handle_problem(_request: Request, exc: Exception) -> Response:
    return cast(Problem, exc).response()


async def _handle_http_exception(request: Request, exc: Exception) -> Response:
    """Starlette's own 404 (no route) and 405 (wrong method), and any other HTTPException, as problems."""
    exc = cast(StarletteHTTPException, exc)
    headers = dict(exc.headers or {})
    if exc.status_code == 404:
        return not_found().response()
    if exc.status_code == 405:
        allowed = headers.get("Allow") or headers.get("allow") or "the methods in the API reference"
        problem = Problem(
            "method_not_allowed", f"{request.method} is not allowed on this path. Use: {allowed}.", headers=headers
        )
        return problem.response()
    # Nothing in the service raises another HTTPException; if the framework ever does, its status is kept under one
    # registered code, and its (framework-written) detail is not echoed.
    try:
        phrase = HTTPStatus(exc.status_code).phrase
    except ValueError:
        phrase = "Error"
    detail = f"{exc.status_code} {phrase}: the request was refused before it reached the service."
    return Problem("http_error", detail, status=exc.status_code, headers=headers).response()


async def _handle_validation_error(_request: Request, exc: Exception) -> Response:
    """422 with one {path, message} per problem. The client's input is never echoed back."""
    errors = [
        {"path": _field_path(error.get("loc", ())), "message": error.get("msg", "")}
        for error in cast(RequestValidationError, exc).errors()
    ]
    problem = Problem(
        "invalid_request",
        "The request is not valid. Fix the fields listed in errors and send it again.",
        extra={"errors": errors},
    )
    return problem.response()


async def _handle_unexpected(_request: Request, exc: Exception) -> Response:
    """Last resort, for an error that escapes the request middleware. The trace goes to the log only."""
    logger.error("unhandled error", exc_info=exc)
    return internal_error().response()


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(Problem, _handle_problem)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(Exception, _handle_unexpected)
