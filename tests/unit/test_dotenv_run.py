"""scripts/dotenv_run.py: .env fills gaps in the environment and never overrides it (assumption A24)."""

from __future__ import annotations

from pathlib import Path

from scripts.dotenv_run import environment_with_dotenv, main


def test_the_environment_wins_over_dotenv(tmp_path: Path) -> None:
    file = tmp_path / ".env"
    file.write_text("DATABASE_URL=postgresql://from-dotenv/db\nSEED_TERM=2\n", encoding="utf-8")

    env = environment_with_dotenv({"DATABASE_URL": "postgresql://from-environment/db"}, file)

    assert env["DATABASE_URL"] == "postgresql://from-environment/db"
    assert env["SEED_TERM"] == "2"


def test_a_missing_dotenv_changes_nothing(tmp_path: Path) -> None:
    assert environment_with_dotenv({"A": "1"}, tmp_path / "missing.env") == {"A": "1"}


def test_no_command_is_a_usage_error() -> None:
    assert main([]) == 2
    assert main(["--"]) == 2
