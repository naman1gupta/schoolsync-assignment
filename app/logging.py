"""JSON logs, one object per line, each carrying the request_id, tenant and job_id of the work in progress.

The three ids live in context variables: the request middleware sets request_id, the tenancy middleware sets
tenant, and `job_context` sets job_id and tenant for the lines a job writes (a worker thread has no request to take a
tenant from). Every log line picks them up, so a line written deep inside a service still says which request or job,
and which school group, it belongs to. Extra fields can't replace these members.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
tenant_var: ContextVar[str | None] = ContextVar("tenant", default=None)
job_id_var: ContextVar[str | None] = ContextVar("job_id", default=None)

# Marks the handler configure_logging installs, so calling it again replaces that handler and nothing else.
_OUR_HANDLER = "_schoolsync_json"


class JsonFormatter(logging.Formatter):
    """One JSON object per record. Extra fields go in `extra={"fields": {...}}`; a traceback goes in "exception"."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": request_id_var.get(),
            "tenant": tenant_var.get(),
            "job_id": job_id_var.get(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, Mapping):
            for name, value in fields.items():
                entry.setdefault(name, value)
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str, ensure_ascii=False)


@contextmanager
def job_context(job_id: object, tenant: str) -> Iterator[None]:
    """Every line written inside names this job and its school group."""
    job_token = job_id_var.set(str(job_id))
    tenant_token = tenant_var.set(tenant)
    try:
        yield
    finally:
        tenant_var.reset(tenant_token)
        job_id_var.reset(job_token)


def configure_logging(level: str = "INFO") -> None:
    """Send every log record, uvicorn's included, to stdout as JSON. Safe to call more than once."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _OUR_HANDLER, False):
            root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    setattr(handler, _OUR_HANDLER, True)
    root.addHandler(handler)
    root.setLevel(level)

    # uvicorn's own loggers: drop its plain-text handlers and let records reach ours.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
    # The request middleware writes one access line per request; uvicorn's would be a second, poorer one.
    logging.getLogger("uvicorn.access").disabled = True
