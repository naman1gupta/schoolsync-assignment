"""JSON log lines carry the request, tenant and job ids from context; uvicorn's loggers go the same way."""

from __future__ import annotations

import json
import logging
import sys

from app.logging import JsonFormatter, configure_logging, job_context, job_id_var, request_id_var, tenant_var


def record(message: str, **extra: object) -> logging.LogRecord:
    rec = logging.LogRecord("schoolsync.test", logging.INFO, __file__, 1, message, None, None)
    for key, value in extra.items():
        setattr(rec, key, value)
    return rec


def test_one_json_object_with_the_ids_from_context() -> None:
    tokens = [request_id_var.set("req-1"), tenant_var.set("sunrise"), job_id_var.set("job-9")]
    try:
        line = JsonFormatter().format(record("built", fields={"rows_loaded": 3}))
    finally:
        for var, token in zip((request_id_var, tenant_var, job_id_var), tokens, strict=True):
            var.reset(token)

    entry = json.loads(line)
    assert entry["message"] == "built"
    assert (entry["request_id"], entry["tenant"], entry["job_id"]) == ("req-1", "sunrise", "job-9")
    assert entry["rows_loaded"] == 3
    assert entry["level"] == "info"


def test_a_job_context_names_the_job_and_its_tenant_and_then_lets_go() -> None:
    with job_context("job-7", "green_valley"):
        entry = json.loads(JsonFormatter().format(record("build claimed")))

    assert (entry["job_id"], entry["tenant"]) == ("job-7", "green_valley")
    assert (job_id_var.get(), tenant_var.get()) == (None, None)


def test_extra_fields_never_replace_the_ids_or_the_message() -> None:
    with job_context("job-7", "green_valley"):
        fields = {"tenant": "sunrise", "job_id": "forged", "message": "forged", "version": 2}
        entry = json.loads(JsonFormatter().format(record("build queued", fields=fields)))

    assert (entry["tenant"], entry["job_id"], entry["message"]) == ("green_valley", "job-7", "build queued")
    assert entry["version"] == 2


def test_a_traceback_stays_on_the_same_line() -> None:
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        rec = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed", None, exc_info=sys.exc_info())
    line = JsonFormatter().format(rec)

    assert "\n" not in line
    assert "RuntimeError: boom" in json.loads(line)["exception"]


def test_configure_logging_installs_one_json_handler_and_quiets_uvicorn_access() -> None:
    configure_logging("INFO")
    configure_logging("INFO")

    ours = [h for h in logging.getLogger().handlers if isinstance(h.formatter, JsonFormatter)]
    assert len(ours) == 1
    assert logging.getLogger("uvicorn.access").disabled
    assert logging.getLogger("uvicorn.error").propagate
    assert not logging.getLogger("uvicorn.error").handlers
