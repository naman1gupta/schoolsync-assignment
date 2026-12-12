"""Every error is application/problem+json (RFC 9457): type, title, status, detail, plus request_id.

- `Problem` is the exception our own code raises.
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
    """An error our code answers with. `detail` says what the client can do next."""

    def __init__(
        self,
        status: int,
        code: str,
        title: str,
        detail: str,
        *,
        headers: Mapping[str, str] | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.title = title
        self.detail = detail
        self.headers = dict(headers or {})
        self.extra = dict(extra or {})

    def response(self) -> JSONResponse:
        body = problem_body(self.status, self.code, self.title, self.detail, request_id_var.get(), self.extra)
        return JSONResponse(body, status_code=self.status, headers=self.headers, media_type=PROBLEM_MEDIA_TYPE)


# -- problems used in more than one place ------------------------------------------------------------------------


def unauthorized() -> Problem:
    """The same answer for a missing, empty and unknown key."""
    return Problem(
        401,
        "unauthorized",
        "Missing or unknown API key",
        "Send your school group's API key in the X-Api-Key header.",
    )


def not_found(detail: str = "Nothing exists at this path. Check the path against the API reference.") -> Problem:
    """A 404. With the default detail it is the same body whatever was missing (another tenant's path included)."""
    return Problem(404, "not_found", "Not found", detail)


def invalid_design(error: InvalidDesign, code: str, what: str) -> Problem:
    """A 422 listing every rule the body breaks, each as {path, message}, the shape FastAPI's own 422s use."""
    errors = [{"path": _field_path(("body", *item.path)), "message": item.message} for item in error.errors]
    rules = "a rule" if len(errors) == 1 else f"{len(errors)} rules"
    return Problem(
        422,
        code,
        f"Invalid {what}",
        f"The {what} breaks {rules}. Fix the fields listed in errors and send it again.",
        extra={"errors": errors},
    )


def invalid_cursor(reason: str) -> Problem:
    return Problem(
        422,
        "invalid_cursor",
        "Invalid cursor",
        f"The cursor can't be used here ({reason}). Send the next_cursor of the previous page unchanged, "
        "or leave cursor out to start from the first page.",
    )


def internal_error() -> Problem:
    return Problem(
        500,
        "internal_error",
        "Internal server error",
        "Something went wrong on our side. Try again; if it keeps failing, report the request_id.",
    )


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
            405,
            "method_not_allowed",
            "Method not allowed",
            f"{request.method} is not allowed on this path. Use: {allowed}.",
            headers=headers,
        )
        return problem.response()
    try:
        phrase = HTTPStatus(exc.status_code).phrase
    except ValueError:
        phrase = "Error"
    code = phrase.lower().replace(" ", "_").replace("-", "_")
    return Problem(exc.status_code, code, phrase, str(exc.detail), headers=headers).response()


async def _handle_validation_error(_request: Request, exc: Exception) -> Response:
    """422 with one {path, message} per problem. The client's input is never echoed back."""
    errors = [
        {"path": _field_path(error.get("loc", ())), "message": error.get("msg", "")}
        for error in cast(RequestValidationError, exc).errors()
    ]
    problem = Problem(
        422,
        "invalid_request",
        "Invalid request",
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
