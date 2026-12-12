"""Log guarantees for every test in tests/api and tests/db, checked once when the session ends (tests/conftest.py).

Every record written while those tests run is formatted the way production formats it (app.logging.JsonFormatter), at
the moment it is written, so the context ids are the real ones. At the end of the session:

- every line is one JSON object (a hostile source_name with a newline, or a traceback, stays inside its line);
- no API key appears anywhere: neither the seed's keys nor any X-Api-Key value a test sent (tests/api/contract.py
  records every one);
- request lines (logger schoolsync.access) carry a request_id, and a tenant unless the key was refused (401) or the
  request went to a test app built without the tenancy middleware on purpose (its request id starts with
  NO_TENANCY_MIDDLEWARE);
- job lines (any line with a job_id) carry a tenant, and no build line is written outside both a request and a job.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Iterable, Sequence

from app.config import ROOT
from app.logging import JsonFormatter

SEED_KEYS: frozenset[str] = frozenset(json.loads((ROOT / "seed" / "tenants.json").read_text(encoding="utf-8")))
SENT_KEYS: set[str] = set()  # every X-Api-Key value a test sent through the contract client
MIN_SECRET_LENGTH = 8  # shorter values tests send ("", "x", "key-gv") are too common to search for
TENANT_PATH = re.compile(r"^/v1/tenants/[^/]+/")
JOB_MESSAGES = frozenset({"build claimed", "build queued"})
NO_TENANCY_MIDDLEWARE = "test-no-tenancy-middleware-"


class Capture(logging.Handler):
    """Keeps every record as the line production would write."""

    def __init__(self) -> None:
        super().__init__(logging.NOTSET)
        self.setFormatter(JsonFormatter())
        self.lines: list[str] = []
        self._guard = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception as error:  # a record the formatter can't write is itself a broken line
            line = f"<the formatter failed: {type(error).__name__}>"
        with self._guard:
            self.lines.append(line)


def secrets() -> set[str]:
    return set(SEED_KEYS) | SENT_KEYS


def violations(lines: Sequence[str], keys: Iterable[str]) -> list[str]:
    """Every broken guarantee, each said without repeating a key."""
    found: list[str] = []
    for number, line in enumerate(lines, 1):
        try:
            entry = json.loads(line)
        except ValueError:
            found.append(f"line {number} is not JSON: {line[:80]!r}")
            continue
        if not isinstance(entry, dict) or "\n" in line:
            found.append(f"line {number} is not one JSON object on one line")
            continue
        found.extend(f"line {number} ({entry.get('logger')}: {entry.get('message')!r}): {p}" for p in _broken(entry))
    text = "\n".join(lines)
    for key in sorted(k for k in keys if len(k) >= MIN_SECRET_LENGTH):
        if key in text or json.dumps(key)[1:-1] in text:
            found.append(f"an API key ending ...{key[-3:]} ({len(key)} characters) appears in the logs")
    return found


def _broken(entry: dict[str, object]) -> list[str]:
    broken = []
    if entry.get("logger") == "schoolsync.access":
        if not entry.get("request_id"):
            broken.append("a request line without a request_id")
        if "tenant" not in entry:
            broken.append("a request line without a tenant member")
        elif (
            TENANT_PATH.match(str(entry.get("path") or ""))
            and entry.get("status") != 401
            and not str(entry.get("request_id")).startswith(NO_TENANCY_MIDDLEWARE)
            and not entry["tenant"]
        ):
            broken.append(
                f"a request on a school group's path, past the key check, without its tenant "
                f"({entry.get('status')} {str(entry.get('path'))[:80]!r})"
            )
    if entry.get("job_id") and not entry.get("tenant"):
        broken.append("a job line without a tenant")
    if entry.get("message") in JOB_MESSAGES and not entry.get("job_id"):
        broken.append("a job line without a job_id")
    if entry.get("logger") == "schoolsync.builds" and not (entry.get("request_id") or entry.get("job_id")):
        broken.append("a build line outside both a request and a job")
    return broken
