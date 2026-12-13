"""The errors services raise. A service names what went wrong with a registered problem code (docs/api-notes.md
section 14) and says what the client can do next; app/api/errors.py turns a ServiceError into an
application/problem+json response, taking the status and title from the code. Nothing here knows about HTTP, so the
services and the worker never import the web layer (tests/unit/test_architecture.py)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.domain.design import InvalidDesign


class ServiceError(Exception):
    """A refusal, by registered code. `detail` says what happened and what to do next; left out, the API uses the
    code's next step. `headers` (such as Retry-After) and `extra` (extension members such as `errors` or `result`)
    pass through to the problem unchanged."""

    def __init__(
        self,
        code: str,
        detail: str | None = None,
        *,
        headers: Mapping[str, str] | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail: str = detail or ""  # empty: the API sends the code's next step
        self.headers = dict(headers or {})
        self.extra = dict(extra or {})


def not_found(detail: str | None = None) -> ServiceError:
    """A 404. With no detail it is the same body whatever was missing (another tenant's path included)."""
    return ServiceError("not_found", detail)


def invalid_design(error: InvalidDesign, code: str, what: str) -> ServiceError:
    """A 422 listing every rule the input breaks, each as {path, message}, the shape FastAPI's own 422s use."""
    errors = [{"path": ".".join(("body", *map(str, item.path))), "message": item.message} for item in error.errors]
    rules = "a rule" if len(errors) == 1 else f"{len(errors)} rules"
    return ServiceError(
        code,
        f"The {what} breaks {rules}. Fix the fields listed in errors and send it again.",
        extra={"errors": errors},
    )


def invalid_cursor(reason: str) -> ServiceError:
    return ServiceError(
        "invalid_cursor",
        f"The cursor can't be used here ({reason}). Send the next_cursor of the previous page unchanged, "
        "or leave cursor out to start from the first page.",
    )
