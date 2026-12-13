"""Request bodies: read them with a size limit, then parse them into the typed input a service takes.

The routes take the body as bytes (RawBody) instead of letting FastAPI parse it, for two reasons. The route picks
when to parse, so answers come in the contract's order: approve answers 404 (unknown suggestion) and 409 (already
approved) before it looks at the body at all (A30). And app.domain.design reports every rule a body breaks, by field
path, which FastAPI's own models can't (null meaning "left out" in some fields and an error in others, A29).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Annotated, Final, TypeVar

from fastapi import Depends, Request

from app.api.errors import Problem
from app.domain.design import InvalidDesign
from app.services.errors import invalid_design

_T = TypeVar("_T")

MAX_BODY_BYTES: Final = 1024 * 1024
"""The largest body accepted. A suggestion of 200 columns is about 40 KB; nothing this API takes comes close."""


def _too_large() -> Problem:
    return Problem("body_too_large", f"The body may be at most {MAX_BODY_BYTES} bytes. Send a smaller body.")


def invalid_json(detail: str) -> Problem:
    return Problem("invalid_request", detail, extra={"errors": [{"path": "body", "message": detail}]})


async def raw_body(request: Request) -> bytes:
    """The body's bytes; a 413 as soon as it passes MAX_BODY_BYTES, before the rest is read."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise _too_large()
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise _too_large()
    return bytes(body)


def _refuse_constant(name: str) -> object:
    raise ValueError(f"{name} is not JSON")


def parse_json(body: bytes) -> object:
    """The body as JSON: strict UTF-8, and no NaN or Infinity (Python's json accepts them; JSON doesn't). A 422 for
    anything else, which never echoes the body back."""
    if not body.strip():
        raise invalid_json("The body is empty. Send a JSON object.")
    try:
        return json.loads(body.decode("utf-8"), parse_constant=_refuse_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):  # JSONDecodeError is a ValueError
        raise invalid_json("The body is not valid JSON. Send a JSON object, encoded as UTF-8.") from None


def parse_body(body: bytes, parse: Callable[[object], _T], code: str, what: str) -> _T:
    """The body as the typed input a service takes: JSON first, then the domain's parser, which reports every rule
    the body breaks (a 422 named `code`, about the `what`)."""
    payload = parse_json(body)
    try:
        return parse(payload)
    except InvalidDesign as error:
        raise invalid_design(error, code, what) from None


RawBody = Annotated[bytes, Depends(raw_body)]
