"""The session-wide log check (tests/logcheck.py) finds each broken guarantee, and says so without leaking a key."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.logcheck import violations

KEY = "sk-test-SECRET-1234567890"


def line(**members: Any) -> str:
    entry = {"logger": "schoolsync.test", "message": "m", "request_id": None, "tenant": None, "job_id": None}
    return json.dumps(entry | members)


GOOD = [
    line(logger="schoolsync.access", request_id="r1", tenant="sunrise", path="/v1/tenants/sunrise/jobs/x", status=404),
    line(logger="schoolsync.access", request_id="r2", tenant=None, path="/v1/tenants/sunrise/jobs/x", status=401),
    line(logger="schoolsync.access", request_id="r3", tenant=None, path="/healthz", status=200),
    line(logger="schoolsync.builds", message="build queued", request_id="r4", tenant="sunrise", job_id="j1"),
    line(logger="schoolsync.worker", message="build claimed", tenant="sunrise", job_id="j1"),
    line(logger="schoolsync.builds", message="build finished", tenant="sunrise", job_id="j1"),
    line(logger="schoolsync.worker", message="worker started"),
    line(message="a name with a\nnewline, escaped"),
    line(logger="schoolsync.access", request_id="test-no-tenancy-middleware-1", path="/v1/tenants/x/y", status=500),
]

BROKEN = {
    "not JSON": "build finished",
    "two objects on one line": line() + line(),
    "a JSON array": "[1, 2]",
    "a request line without a request_id": line(logger="schoolsync.access", tenant="sunrise", path="/healthz"),
    "a request line without a tenant member": json.dumps({"logger": "schoolsync.access", "request_id": "r"}),
    "a tenant request past the key check without its tenant": line(
        logger="schoolsync.access", request_id="r", path="/v1/tenants/sunrise/jobs/x", status=404
    ),
    "a job line without a tenant": line(logger="schoolsync.builds", message="build finished", job_id="j1"),
    "a claimed line without a job_id": line(logger="schoolsync.worker", message="build claimed", tenant="sunrise"),
    "a build line outside a request and a job": line(logger="schoolsync.builds", message="swap waiting for locks"),
    "a key in a message": line(message=f"key {KEY} refused"),
    "a key in a field": line(message="m", header=KEY),
}


def test_clean_lines_pass() -> None:
    assert violations(GOOD, [KEY]) == []


@pytest.mark.parametrize("broken", BROKEN.values(), ids=BROKEN.keys())
def test_each_broken_guarantee_is_found(broken: str) -> None:
    assert len(violations([*GOOD, broken], [KEY])) == 1


def test_a_leaked_key_is_reported_without_being_repeated() -> None:
    (found,) = violations([line(message=KEY)], [KEY])

    assert KEY not in found
    assert found.endswith("appears in the logs")


def test_short_values_sent_as_keys_are_not_searched_for() -> None:
    assert violations([line(message="refused key-gv")], ["key-gv", ""]) == []
