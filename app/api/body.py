"""Request bodies: read them with a size limit, and parse them as JSON where the service decides to.

The routes take the body as bytes (RawBody) instead of letting FastAPI parse it, for two reasons. The service checks
its rules in the contract's order: approve answers 404 (unknown suggestion) and 409 (already approved) before it looks
at the body at all. And app.domain.design reports every rule a body breaks, by field path, which FastAPI's own models
can't (null meaning "left out" in some fields and an error in others, A29).
"""

from __future__ import annotations

import json
from typing import Annotated, Final

from fastapi import Depends, Request

from app.api.errors import Problem

MAX_BODY_BYTES: Final = 1024 * 1024
"""The largest body accepted. A suggestion of 200 columns is about 40 KB; nothing this API takes comes close."""


def _too_large() -> Problem:
    return Problem(
        413,
        "body_too_large",
        "Request body too large",
        f"The body may be at most {MAX_BODY_BYTES} bytes. Send a smaller body.",
    )


def invalid_json(detail: str) -> Problem:
    return Problem(
        422, "invalid_request", "Invalid request", detail, extra={"errors": [{"path": "body", "message": detail}]}
    )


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


RawBody = Annotated[bytes, Depends(raw_body)]
