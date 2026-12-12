"""Time Green Valley attendance (250,000 raw rows): check it, then build it, against the running service.

    make run      # in one terminal
    make bench    # in another; RUNS=5 make bench for more runs

Each run posts the term 1 suggestion (the checks run on every raw row) and then builds its version, polling the job
until it ends. The build's own steps come from the job's timings (an internal column, read from DATABASE_URL). The
table also shows the end-to-end build time as a client sees it: that includes up to one worker poll (JOB_POLL_S,
200 ms) and this script's own polling (50 ms).

BASE_URL is where the service runs and DATABASE_URL the database it uses, both read as the public tests read them:
the environment first, then .env (BASE_URL defaults to http://localhost:8000).
"""

from __future__ import annotations

import json
import os
import platform
import statistics
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

import httpx
import psycopg

from app.config import ROOT, get_settings
from scripts.dotenv_run import DOTENV, environment_with_dotenv

TENANT: Final = "green_valley"
DATASET: Final = "attendance"
STEPS: Final = ("read", "reject", "load", "index", "analyze", "verify", "swap")
TARGET_S: Final = 10.0


def _api_key() -> str:
    keys: dict[str, str] = json.loads((ROOT / "seed" / "tenants.json").read_text(encoding="utf-8"))
    return next(key for key, tenant in keys.items() if tenant == TENANT)


def _machine(conn: psycopg.Connection) -> list[str]:
    cpu = platform.processor() or platform.machine()
    memory = ""
    if sys.platform == "darwin":
        cpu = subprocess.run(
            ["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True
        ).stdout.strip()
        size = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout.strip()
        memory = f"{int(size) / 2**30:.0f} GiB" if size.isdigit() else ""
    elif hasattr(os, "sysconf"):
        memory = f"{os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 2**30:.0f} GiB"
    row = conn.execute("SELECT version()").fetchone()
    postgres = str(row[0]).split(" on ")[0] if row else "unknown"
    return [
        f"CPU: {cpu} ({os.cpu_count()} cores)",
        f"RAM: {memory or 'unknown'}",
        f"OS: {platform.platform()}",
        f"Python: {platform.python_version()}",
        f"Database: {postgres}",
    ]


def _run(http: httpx.Client, conn: psycopg.Connection, suggestion: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    response = http.post("/suggestions", json=suggestion)
    check_s = time.perf_counter() - started
    response.raise_for_status()
    result = response.json()
    if result["decision"] != "approved":
        raise SystemExit(f"bench: the suggestion was {result['decision']}, not approved: {result['checks']}")

    started = time.perf_counter()
    response = http.post(f"/datasets/{DATASET}/builds", json={"version": result["version"]})
    response.raise_for_status()
    job_id = response.json()["job_id"]
    while True:
        job = http.get(f"/jobs/{job_id}").json()
        if job["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.05)
    build_s = time.perf_counter() - started
    if job["status"] != "succeeded":
        raise SystemExit(f"bench: the build failed: {job['error']}")
    return {"check_s": check_s, "build_s": build_s, "job": job, "timings": _final_timings(conn, job_id)}


def _final_timings(conn: psycopg.Connection, job_id: str, wait_s: float = 5.0) -> dict[str, float]:
    """The job's step timings once they include the swap and the total. The job is marked succeeded inside the swap's
    transaction, and those two are recorded just after it commits, so a client that polls fast can see `succeeded`
    first; reading at once would show a total of 0."""
    deadline = time.monotonic() + wait_s
    while True:
        row = conn.execute("SELECT timings FROM jobs WHERE job_id = %s", (job_id,)).fetchone()
        timings: dict[str, float] = row[0] if row and row[0] else {}
        if "total" in timings or time.monotonic() > deadline:
            return timings
        time.sleep(0.02)


def service_url(environ: Mapping[str, str], dotenv_path: Path = DOTENV) -> str:
    """BASE_URL as the public-test runner reads it: the environment first, then .env, then the default."""
    return environment_with_dotenv(environ, dotenv_path).get("BASE_URL", "http://localhost:8000").rstrip("/")


def main() -> int:
    runs = int(environment_with_dotenv(os.environ).get("RUNS", "3"))
    base_url = service_url(os.environ)
    suggestion = json.loads((ROOT / "suggestions" / "term_1" / f"{TENANT}_{DATASET}.json").read_text(encoding="utf-8"))
    suggestion = {"dataset": DATASET, "columns": suggestion["columns"]}
    http = httpx.Client(base_url=f"{base_url}/v1/tenants/{TENANT}", headers={"X-Api-Key": _api_key()}, timeout=300)
    try:
        http.get(f"{base_url}/healthz").raise_for_status()
    except httpx.HTTPError as error:
        print(f"bench: no service at {base_url} ({error}). Start it with `make run` first.", file=sys.stderr)
        return 2

    with psycopg.connect(get_settings().database_url, autocommit=True) as conn:
        results = [_run(http, conn, suggestion) for _ in range(runs)]
        machine = _machine(conn)

    received = results[0]["job"]["rows_received"]
    header = ["run", "raw rows", "check s", *[f"{step} s" for step in STEPS], "build s (job)", "build s (client)"]
    lines = [header]
    for number, result in enumerate(results, 1):
        timings = result["timings"]
        lines.append(
            [
                str(number),
                f"{result['job']['rows_received']:,}",
                f"{result['check_s']:.2f}",
                *[f"{timings.get(step, 0.0):.2f}" for step in STEPS],
                f"{timings.get('total', 0.0):.2f}",
                f"{result['build_s']:.2f}",
            ]
        )
    widths = [max(len(line[i]) for line in lines) for i in range(len(header))]
    print("| " + " | ".join(cell.rjust(widths[i]) for i, cell in enumerate(header)) + " |")
    print("|" + "|".join("-" * (width + 2) for width in widths) + "|")
    for line in lines[1:]:
        print("| " + " | ".join(cell.rjust(widths[i]) for i, cell in enumerate(line)) + " |")

    build_total = statistics.median(r["timings"].get("total", r["build_s"]) for r in results)
    check = statistics.median(r["check_s"] for r in results)
    job = results[-1]["job"]
    print()
    print(
        f"Median of {runs}: check {check:.2f} s ({received / check:,.0f} rows/s), "
        f"build {build_total:.2f} s ({received / build_total:,.0f} rows/s); "
        f"rows {job['rows_received']:,} = {job['rows_loaded']:,} loaded + {job['rows_rejected']:,} rejected."
    )
    print(f"Target: a build well under {TARGET_S:.0f} s. {'Met.' if build_total < TARGET_S else 'NOT met.'}")
    print()
    for fact in machine:
        print(fact)
    return 0 if build_total < TARGET_S else 1


if __name__ == "__main__":
    sys.exit(main())
