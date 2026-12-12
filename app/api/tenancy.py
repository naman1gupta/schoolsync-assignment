"""Tenancy: the ONE place that decides which school group a request belongs to (ADR 0001 decision 6, A14, A21).

A pure ASGI middleware in front of every /v1/tenants/... path. It runs before routing and before FastAPI reads the
body, so the order is always:

    401  the X-Api-Key header is missing, empty or not a known key
    404  the key's school group is not the one in the path (another group's path, or a group that doesn't exist)
    then routing and validation (422) and the route itself

The 404 is the same body for another group's path and for a group that doesn't exist, and it never says why.
Routes get the resolved TenantContext through app.api.deps, which fails loudly if this middleware didn't run.
Only HTTP is handled: the API has no WebSocket routes.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from starlette.types import ASGIApp, Receive, Scope, Send

from app.api.errors import not_found, unauthorized
from app.logging import tenant_var

TENANT_PREFIX = "/v1/tenants"
API_KEY_HEADER = b"x-api-key"
STATE_KEY = "tenant_context"


@dataclass(frozen=True)
class TenantContext:
    """Who is asking: the school group the API key belongs to."""

    tenant: str


class TenantKeys:
    """API keys, held only as sha256 digests. A lookup compares against every key, with no early exit."""

    def __init__(self, keys: Mapping[str, str]) -> None:
        entries: list[tuple[bytes, str]] = []
        for key, tenant in keys.items():
            if not key or not tenant:
                raise ValueError("every API key and school group must be a non-empty string")
            entries.append((hashlib.sha256(key.encode("utf-8")).digest(), tenant))
        self._entries = tuple(entries)

    @classmethod
    def from_file(cls, path: Path) -> TenantKeys:
        """Read {"api key": "school group", ...}, the shape of seed/tenants.json."""
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
            raise ValueError(f"{path} must be a JSON object mapping API keys to school group names")
        return cls(data)

    @property
    def tenants(self) -> frozenset[str]:
        return frozenset(tenant for _, tenant in self._entries)

    def lookup(self, presented: bytes) -> str | None:
        """The school group of a presented key, or None. Takes the same time whichever key (if any) matches."""
        if not presented:
            return None
        digest = hashlib.sha256(presented).digest()
        found = None
        for stored, tenant in self._entries:
            if hmac.compare_digest(stored, digest):
                found = tenant
        return found


def route_path(scope: Scope) -> str:
    """The path the router matches: scope["path"] without the root_path a proxy may mount the app under.

    The same rule as Starlette's router, so this middleware checks exactly the tenant the route will receive.
    """
    path: str = scope["path"]
    root_path: str = scope.get("root_path", "")
    if not root_path or not path.startswith(root_path):
        return path
    if path == root_path:
        return ""
    return path[len(root_path) :] if path[len(root_path)] == "/" else path


def is_tenant_path(path: str) -> bool:
    return path == TENANT_PREFIX or path.startswith(TENANT_PREFIX + "/")


def path_tenant(path: str) -> str:
    """The school group named in a tenant path ("" if none). `path` is percent-decoded, as the router sees it."""
    return path[len(TENANT_PREFIX) + 1 :].split("/", 1)[0]


def _api_key(scope: Scope) -> bytes:
    """The X-Api-Key header, or b"" when it is missing or sent more than once."""
    values = [value for name, value in scope.get("headers", []) if name == API_KEY_HEADER]
    return values[0] if len(values) == 1 else b""


class TenancyMiddleware:
    def __init__(self, app: ASGIApp, keys: TenantKeys) -> None:
        self.app = app
        self.keys = keys

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = route_path(scope) if scope["type"] == "http" else ""  # lifespan scopes have no path
        if not is_tenant_path(path):
            await self.app(scope, receive, send)
            return

        tenant = self.keys.lookup(_api_key(scope))
        if tenant is None:
            await unauthorized().response()(scope, receive, send)
            return

        tenant_var.set(tenant)  # the access log names who asked, whatever happens next
        if path_tenant(path) != tenant:
            await not_found().response()(scope, receive, send)
            return

        scope.setdefault("state", {})[STATE_KEY] = TenantContext(tenant=tenant)
        await self.app(scope, receive, send)
