"""API keys: held as digests, compared against every key, and paths matched exactly (assumption A21)."""

from __future__ import annotations

import hmac
import json
from pathlib import Path

import pytest
from starlette._utils import get_route_path

from app.api import tenancy
from app.api.tenancy import TenantKeys, is_tenant_path, path_tenant, route_path
from app.config import ROOT

KEYS = {"key-gv-1": "green_valley", "key-sr": "sunrise", "key-gv-2": "green_valley"}


def test_a_known_key_finds_its_school_group() -> None:
    keys = TenantKeys(KEYS)
    assert keys.lookup(b"key-sr") == "sunrise"
    assert keys.lookup(b"key-gv-2") == "green_valley"  # two keys for one group: key rotation


@pytest.mark.parametrize("presented", [b"", b"key-s", b"key-sr ", b"KEY-SR", b"nope"])
def test_an_unknown_or_empty_key_finds_nothing(presented: bytes) -> None:
    assert TenantKeys(KEYS).lookup(presented) is None


def test_every_stored_key_is_compared_even_after_a_match(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    real_compare = hmac.compare_digest

    def counting_compare(a: bytes, b: bytes) -> bool:
        calls.append(1)
        return real_compare(a, b)

    monkeypatch.setattr(tenancy.hmac, "compare_digest", counting_compare)
    assert TenantKeys(KEYS).lookup(b"key-gv-1") == "green_valley"  # the first key matches...
    assert len(calls) == len(KEYS)  # ...and every other key is still compared


def test_keys_are_held_only_as_digests() -> None:
    keys = TenantKeys(KEYS)
    held = repr(vars(keys))
    assert all(key not in held for key in KEYS)


def test_the_seed_key_file_loads() -> None:
    keys = TenantKeys.from_file(ROOT / "seed" / "tenants.json")
    assert keys.tenants == frozenset({"green_valley", "sunrise"})


@pytest.mark.parametrize("content", [[], {"key": 1}, {"": "green_valley"}, {"key": ""}])
def test_a_key_file_of_the_wrong_shape_is_refused(tmp_path: Path, content: object) -> None:
    path = tmp_path / "tenants.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(ValueError, match=r"non-empty|JSON object"):
        TenantKeys.from_file(path)


@pytest.mark.parametrize(
    ("path", "is_tenant", "tenant"),
    [
        ("/v1/tenants/green_valley/datasets/x/versions", True, "green_valley"),
        ("/v1/tenants/green_valley", True, "green_valley"),
        ("/v1/tenants/", True, ""),
        ("/v1/tenants", True, ""),
        ("/v1/tenants//datasets", True, ""),
        ("/v1/tenantsX/green_valley", False, None),
        ("/healthz", False, None),
    ],
)
def test_tenant_paths(path: str, is_tenant: bool, tenant: str | None) -> None:
    assert is_tenant_path(path) is is_tenant
    if is_tenant:
        assert path_tenant(path) == tenant


@pytest.mark.parametrize(
    ("path", "root_path", "expected"),
    [
        ("/v1/tenants/sunrise/x", "", "/v1/tenants/sunrise/x"),
        ("/api/v1/tenants/sunrise/x", "/api", "/v1/tenants/sunrise/x"),
        ("/apiv1/tenants/sunrise/x", "/api", "/apiv1/tenants/sunrise/x"),
        ("/api", "/api", ""),
        ("/elsewhere/v1/tenants/sunrise", "/api", "/elsewhere/v1/tenants/sunrise"),
    ],
)
def test_route_path_is_the_path_the_router_matches(path: str, root_path: str, expected: str) -> None:
    """Starlette's router matches get_route_path(scope); the middleware must judge that same path (A21)."""
    scope = {"type": "http", "path": path, "root_path": root_path}
    assert route_path(scope) == get_route_path(scope) == expected
