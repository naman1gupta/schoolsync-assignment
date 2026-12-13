"""The outermost middleware: a request id for every request, one access log line, and a last-resort 500.

- An incoming X-Request-ID is kept only if it is 1 to 128 characters from A-Z a-z 0-9 . _ : - ; otherwise a new one
  is generated. It is echoed in the response header, carried by every log line and every problem body (A23).
- One JSON access line per request: request_id, tenant, method, path, status, duration_ms. Headers, and so API
  keys, are never logged.
- An exception that escapes the app is logged with its traceback, and the client gets a 500 problem with the
  request_id and no trace.

A pure ASGI middleware (not BaseHTTPMiddleware), so it sees every response, including the tenancy middleware's
401 and 404, without wrapping the app in extra tasks.
"""

from __future__ import annotations

import logging
import re
import time
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.errors import internal_error
from app.logging import request_id_var, tenant_var

REQUEST_ID_HEADER = b"x-request-id"
_SAFE_REQUEST_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}")

access_log = logging.getLogger("schoolsync.access")
error_log = logging.getLogger("schoolsync.errors")


def sanitize_request_id(value: str | None) -> str:
    """Keep a client's request id only if it is short and plain; otherwise make a new one (32 hex characters)."""
    if value is not None and _SAFE_REQUEST_ID.fullmatch(value):
        return value
    return uuid.uuid4().hex


def _incoming_request_id(scope: Scope) -> str | None:
    for name, value in scope.get("headers", []):
        if name == REQUEST_ID_HEADER:
            return str(value.decode("latin-1"))
    return None


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = sanitize_request_id(_incoming_request_id(scope))
        request_id_token = request_id_var.set(request_id)
        tenant_token = tenant_var.set(None)
        started = time.perf_counter()
        status = 500
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status = message["status"]
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != REQUEST_ID_HEADER]
                message["headers"] = [*headers, (REQUEST_ID_HEADER, request_id.encode("latin-1"))]
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            error_log.exception("unhandled error")
            if not response_started:
                await internal_error().response()(scope, receive, send_with_request_id)
        finally:
            access_log.info(
                "request",
                extra={
                    "fields": {
                        "method": scope.get("method"),
                        "path": scope.get("path"),
                        "status": status,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    }
                },
            )
            tenant_var.reset(tenant_token)
            request_id_var.reset(request_id_token)
