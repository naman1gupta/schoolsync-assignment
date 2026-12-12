"""JSON logs, one object per line, each carrying the request_id, tenant and job_id of the work in progress.

The three ids live in context variables: the request middleware sets request_id, the tenancy middleware sets
tenant, and the build worker sets job_id. Every log line picks them up, so a line written deep inside a service
still says which request or job it belongs to.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Mapping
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
            entry.update(fields)
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str, ensure_ascii=False)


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
