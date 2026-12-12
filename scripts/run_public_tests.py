"""Run tests/public (the brief's public tests) against a live service. `make test` and `make test-cycle` use it.

    python -m scripts.run_public_tests [--cycle] [pytest arguments...]

Which service:
  - If BASE_URL (default http://localhost:8000) answers GET /healthz, the tests run against it, with DATABASE_URL as
    the database that service reads (the public kit adds small zz_ datasets to raw_records there).
  - Otherwise this script makes its own. It resets TEST_DATABASE_URL (refusing anything that doesn't look like a test
    database), migrates it and loads the term 1 seed. Then it starts `python -m app` against that database on a free
    port, waits for /healthz, runs the tests, and always stops the server, Ctrl-C included.

--cycle runs the whole term 1 -> term 2 story, always on a temporary server because it changes the database. It runs
the public tests on term 1, loads the term 2 seed into the same database, and runs them again. Tests marked term1
skip themselves once term 2 is there; tests marked term2 need it.

Settings come from the environment, then .env (real environment variables win). Every other argument goes to pytest.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import NoReturn

from psycopg.conninfo import conninfo_to_dict

from scripts import testdb
from scripts.dotenv_run import environment_with_dotenv

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASE_URL = "http://localhost:8000"
STARTUP_TIMEOUT_S = 30.0


class RunnerError(RuntimeError):
    """Something to tell the person running the tests, in one line."""


def split_arguments(argv: Sequence[str]) -> tuple[bool, list[str]]:
    """(cycle?, the arguments for pytest)."""
    return "--cycle" in argv, [arg for arg in argv if arg != "--cycle"]


def answers_healthz(base_url: str, timeout: float = 1.0) -> bool:
    url = f"{base_url.rstrip('/')}/healthz"
    if not url.startswith(("http://", "https://")):
        return False
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 (only http(s), checked above)
            return bool(response.status == 200)
    except (OSError, ValueError):  # refused, timed out, an HTTP error status, or a malformed URL
        return False


def database_name(url: str) -> str:
    """For messages: only the database's name, never the URL, which may hold a password."""
    return str(conninfo_to_dict(url).get("dbname") or "?")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def run_pytest(base_url: str, database_url: str, pytest_args: Sequence[str], env: Mapping[str, str]) -> int:
    command = [sys.executable, "-m", "pytest", "tests/public", *pytest_args]
    child_env = {**env, "BASE_URL": base_url, "DATABASE_URL": database_url}
    return subprocess.run(command, cwd=ROOT, env=child_env, check=False).returncode


def _log_tail(log_path: Path, lines: int = 20) -> str:
    return "\n".join(log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])


def _wait_until_healthy(server: subprocess.Popen[bytes], base_url: str, log_path: Path) -> None:
    deadline = time.monotonic() + STARTUP_TIMEOUT_S
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RunnerError(
                f"the temporary server stopped while starting (exit code {server.returncode}). "
                f"Its log, {log_path}, ends with:\n{_log_tail(log_path)}"
            )
        if answers_healthz(base_url):
            return
        time.sleep(0.2)
    raise RunnerError(f"the temporary server did not answer {base_url}/healthz within {STARTUP_TIMEOUT_S:.0f}s")


def _stop(server: subprocess.Popen[bytes]) -> None:
    if server.poll() is not None:
        return
    server.terminate()  # SIGTERM: uvicorn finishes open requests, runs the lifespan's shutdown and exits
    try:
        server.wait(timeout=10)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()


@contextmanager
def temporary_server(database_url: str, env: Mapping[str, str]) -> Iterator[str]:
    """`python -m app` against database_url on a free port. Yields its base URL; always stops it."""
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    server_env = {**env, "DATABASE_URL": database_url, "HOST": "127.0.0.1", "PORT": str(port)}
    with tempfile.NamedTemporaryFile("wb", prefix="schoolsync-server-", suffix=".log", delete=False) as log:
        # A session of its own, so Ctrl-C reaches only this script, which then stops the server in order.
        server = subprocess.Popen(
            [sys.executable, "-m", "app"],
            cwd=ROOT,
            env=server_env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    log_path = Path(log.name)
    try:
        _wait_until_healthy(server, base_url, log_path)
        print(f"Temporary server at {base_url}; its log: {log_path}", flush=True)
        yield base_url
    finally:
        _stop(server)


def run_on_temporary_server(cycle: bool, pytest_args: Sequence[str], env: Mapping[str, str]) -> int:
    database_url = testdb.get_test_database_url()
    name = database_name(database_url)
    print(f"Resetting {name}, migrating it and loading the term 1 seed", flush=True)
    testdb.reset(database_url)
    testdb.migrate(database_url)
    testdb.load_seed(database_url, term=1)
    with temporary_server(database_url, env) as base_url:
        print(f"Public tests, term 1 data, database {name}", flush=True)
        status = run_pytest(base_url, database_url, pytest_args, env)
        if not cycle:
            return status
        print(f"Loading the term 2 seed into {name}, then the public tests again", flush=True)
        testdb.load_seed(database_url, term=2)
        term2_status = run_pytest(base_url, database_url, pytest_args, env)
        return status or term2_status


def _exit_on_sigterm(signum: int, _frame: object) -> NoReturn:
    raise SystemExit(128 + signum)  # so `finally` blocks run and the temporary server is stopped


def main(argv: Sequence[str]) -> int:
    cycle, pytest_args = split_arguments(argv)
    env = environment_with_dotenv(os.environ)
    signal.signal(signal.SIGTERM, _exit_on_sigterm)
    try:
        base_url = env.get("BASE_URL", DEFAULT_BASE_URL)
        if not cycle and answers_healthz(base_url):
            database_url = env.get("DATABASE_URL")
            if not database_url:
                raise RunnerError(f"{base_url} is up, but DATABASE_URL is not set: set it to that service's database")
            print(f"Public tests against the running service at {base_url}, database {database_name(database_url)}")
            sys.stdout.flush()
            return run_pytest(base_url, database_url, pytest_args, env)
        if not cycle:
            print(f"Nothing answers {base_url}/healthz, so the tests get a temporary service", flush=True)
        return run_on_temporary_server(cycle, pytest_args, env)
    except (RunnerError, testdb.NotATestDatabaseError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted; the temporary server, if any, was stopped", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
