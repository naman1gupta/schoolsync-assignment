"""Every response the api tests receive is checked against openapi.yaml, automatically (ContractClient).

For each response, check_response finds the contract's operation for (method, path), then the schema for the status
and content type, and validates the body with JSON Schema Draft 2020-12, resolving $refs inside openapi.yaml. A test
fails as soon as a body drifts from the contract, whatever the test itself was looking at.

The schemas are checked STRICTLY. openapi.yaml doesn't set additionalProperties, so as written it would accept any
extra key; the exact-shape rule (CLAUDE.md) says our objects carry exactly the contract's keys. So in the copy checked
here every object schema that lists properties gets additionalProperties: false. Two exceptions, both documented in
docs/api-notes.md: a Problem may carry extension members (RFC 9457), and VersionDetail carries `changes`.

The few operations we add (EXTRA_OPERATIONS) are described here in the same way, so they are checked too.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping
from functools import cache
from typing import Any

import httpx
import yaml
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from app.config import ROOT
from tests.logcheck import SENT_KEYS

JSON, PROBLEM = "application/json", "application/problem+json"
METHODS = ("get", "post", "put", "patch", "delete")


def _problem_responses(*statuses: str) -> dict[str, Any]:
    return {status: {"$ref": "#/components/responses/Problem"} for status in statuses}


EXTRA_OPERATIONS: dict[str, dict[str, Any]] = {
    # docs/api-notes.md section 2: every failing value of a check run, paged.
    "/v1/tenants/{tenant}/suggestions/{suggestion_id}/failures": {
        "get": {
            "responses": {
                "200": {
                    "content": {
                        JSON: {
                            "schema": {
                                "type": "object",
                                "required": ["suggestion_id", "run", "checks", "items", "next_cursor"],
                                "properties": {
                                    "suggestion_id": {"type": "string"},
                                    "run": {"type": "integer", "minimum": 1},
                                    "checks": {
                                        "type": "array",
                                        "items": {
                                            "type": "object",
                                            "required": ["check", "column", "failed", "stored", "capped"],
                                            "properties": {
                                                "check": {"$ref": "#/components/schemas/CheckResult/properties/check"},
                                                "column": {"type": ["string", "null"]},
                                                "failed": {"type": "integer", "minimum": 1},
                                                "stored": {"type": "integer", "minimum": 0},
                                                "capped": {"type": "boolean"},
                                            },
                                        },
                                    },
                                    "items": {
                                        "type": "array",
                                        "items": {
                                            "type": "object",
                                            "required": ["check", "column", "source_file", "source_row", "value"],
                                            "properties": {
                                                "check": {"$ref": "#/components/schemas/CheckResult/properties/check"},
                                                "column": {"type": ["string", "null"]},
                                                "source_file": {"type": "string"},
                                                "source_row": {"type": "integer"},
                                                "value": {"type": ["string", "null"]},
                                            },
                                        },
                                    },
                                    "next_cursor": {"type": ["string", "null"]},
                                },
                            }
                        }
                    }
                },
                **_problem_responses("401", "404", "422"),
            }
        }
    },
    # docs/api-notes.md section 7.
    "/healthz": {
        "get": {
            "responses": {
                "200": {
                    "content": {
                        JSON: {
                            "schema": {
                                "type": "object",
                                "required": ["status"],
                                "properties": {"status": {"const": "ok"}},
                            }
                        }
                    }
                },
                **_problem_responses("503"),
            }
        }
    },
}


def _strict(node: Any) -> Any:
    """A copy of a schema tree in which every object schema that lists properties allows no other keys."""
    if isinstance(node, list):
        return [_strict(item) for item in node]
    if not isinstance(node, dict):
        return node
    strict = {key: _strict(value) for key, value in node.items()}
    if isinstance(strict.get("properties"), dict):
        strict.setdefault("additionalProperties", False)
    return strict


@cache
def contract() -> dict[str, Any]:
    """openapi.yaml, as checked here: our extra operations added, and every object schema strict (see module doc)."""
    doc: dict[str, Any] = yaml.safe_load((ROOT / "openapi.yaml").read_text(encoding="utf-8"))
    doc = copy.deepcopy(doc)
    doc["paths"] = {**doc["paths"], **EXTRA_OPERATIONS}
    schemas = doc["components"]["schemas"]
    schemas["VersionDetail"]["properties"]["changes"] = {"type": ["string", "null"]}
    doc["paths"] = _strict(doc["paths"])
    doc["components"]["schemas"] = {
        name: schema if name == "Problem" else _strict(schema) for name, schema in schemas.items()
    }
    return doc


def contract_operations() -> set[tuple[str, str]]:
    """(METHOD, path template) of every operation openapi.yaml defines, as written there."""
    doc = yaml.safe_load((ROOT / "openapi.yaml").read_text(encoding="utf-8"))
    return {(method.upper(), path) for path, item in doc["paths"].items() for method in item if method in METHODS}


@cache
def _templates() -> list[tuple[re.Pattern[str], str]]:
    return [(re.compile("^" + re.sub(r"\{[^/}]+\}", "[^/]+", path) + "$"), path) for path in contract()["paths"]]


def template_for(path: str) -> str | None:
    """The contract path template a path matches: /v1/tenants/x/jobs/1 -> /v1/tenants/{tenant}/jobs/{job_id}."""
    for pattern, template in _templates():
        if pattern.match(path):
            return template
    return None


def _pointer(*parts: str) -> str:
    return "#/" + "/".join(part.replace("~", "~0").replace("/", "~1") for part in parts)


@cache
def _validator(pointer: str) -> Draft202012Validator:
    """A validator for the schema at `pointer` inside the contract, so its $refs resolve against the contract."""
    root = {**contract(), "$ref": pointer}
    return Draft202012Validator(root)


def _resolve(node: Mapping[str, Any]) -> Mapping[str, Any]:
    """Follow a response object's $ref (e.g. #/components/responses/Problem) inside the contract."""
    while "$ref" in node:
        target: Any = contract()
        for part in node["$ref"].removeprefix("#/").split("/"):
            target = target[part.replace("~1", "/").replace("~0", "~")]
        node = target
    return node


class ContractViolationError(AssertionError):
    """A response that the contract doesn't allow."""


def check_response(method: str, path: str, response: httpx.Response) -> None:
    """Raise ContractViolationError unless the response is one the contract (as checked here) allows."""
    status = response.status_code
    media = response.headers.get("content-type", "").split(";")[0].strip()
    where = f"{method} {path} -> {status}"
    if status >= 400 and media != PROBLEM:
        raise ContractViolationError(f"{where}: an error must be {PROBLEM}, got {media!r}")
    if media not in (JSON, PROBLEM):
        return  # /openapi.yaml, /docs: not JSON, nothing to validate
    template = template_for(path)
    operation = None if template is None else contract()["paths"][template].get(method.lower())
    responses = {} if operation is None else operation["responses"]
    if str(status) in responses:
        pointer_parts: tuple[str, ...] = ("paths", template or "", method.lower(), "responses", str(status))
        documented = _resolve(responses[str(status)])
        if "$ref" in responses[str(status)]:
            pointer_parts = tuple(responses[str(status)]["$ref"].removeprefix("#/").split("/"))
        if media not in documented.get("content", {}):
            raise ContractViolationError(f"{where}: the contract documents no {media} body for this status")
        pointer = _pointer(*pointer_parts, "content", media, "schema")
    elif media == PROBLEM:
        pointer = _pointer("components", "schemas", "Problem")  # an error the operation doesn't list: still a Problem
    else:
        raise ContractViolationError(f"{where}: the contract documents no {status} response for this operation")
    body = json.loads(response.content)
    errors = sorted(_validator(pointer).iter_errors(body), key=lambda error: list(error.absolute_path))
    if errors:
        details = "; ".join(f"{'/'.join(map(str, e.absolute_path)) or '(body)'}: {e.message}" for e in errors[:5])
        raise ContractViolationError(f"{where}: the body breaks the contract: {details}")


class ContractClient(TestClient):
    """A TestClient that checks every response against the contract before the test sees it."""

    def send(self, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        if "x-api-key" in request.headers:
            SENT_KEYS.add(request.headers["x-api-key"])  # the session's log check searches the logs for each
        response = super().send(request, **kwargs)
        response.read()
        check_response(request.method, request.url.path, response)
        return response
