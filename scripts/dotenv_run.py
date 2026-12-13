"""Run a command with .env loaded underneath the real environment.

    python -m scripts.dotenv_run -- python seed/load_seed.py --term 1

Variables already in the environment win; .env (if present) only fills in the ones that are missing. The Makefile
uses this instead of `-include .env`, which would override variables the caller set (assumption A24).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
DOTENV = ROOT / ".env"


def environment_with_dotenv(environ: Mapping[str, str], dotenv_path: Path = DOTENV) -> dict[str, str]:
    """The environment for a child process: `environ`, plus each .env value it doesn't already have."""
    from_file: dict[str, str] = {}
    if dotenv_path.is_file():
        from_file = {key: value for key, value in dotenv_values(dotenv_path).items() if value is not None}
    return {**from_file, **environ}


def main(argv: list[str]) -> int:
    command = argv[1:] if argv[:1] == ["--"] else argv
    if not command:
        print("usage: python -m scripts.dotenv_run -- COMMAND [ARGS...]", file=sys.stderr)
        return 2
    # Replace this process, so the command's exit status and signals (Ctrl-C) pass straight through.
    os.execvpe(command[0], command, environment_with_dotenv(os.environ))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
