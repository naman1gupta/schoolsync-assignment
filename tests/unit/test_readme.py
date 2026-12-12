"""The README and .env.example can't drift from the code: every setting and every make target is documented, and no
tracked file carries a local path or an email address."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from app.config import ROOT, Settings

README = (ROOT / "README.md").read_text(encoding="utf-8")
ENV_EXAMPLE = (ROOT / ".env.example").read_text(encoding="utf-8")
TARGET = re.compile(r"^([a-z][a-z-]*):.*## ", re.MULTILINE)
SETTINGS = sorted(name.upper() for name in Settings.model_fields)
TARGETS = TARGET.findall((ROOT / "Makefile").read_text(encoding="utf-8"))


def test_the_makefile_has_targets_to_check() -> None:
    assert {"setup", "migrate", "seed", "run", "test"} <= set(TARGETS)


@pytest.mark.parametrize("setting", SETTINGS)
def test_every_setting_is_in_the_readme_and_env_example(setting: str) -> None:
    assert f"\n| `{setting}` |" in README, f"README.md's configuration table has no row for {setting}"
    assert re.search(rf"^#? ?{setting}=", ENV_EXAMPLE, re.MULTILINE), f".env.example doesn't mention {setting}"


@pytest.mark.parametrize("target", TARGETS)
def test_every_make_target_is_in_the_readme(target: str) -> None:
    assert f"\n| `make {target}` |" in README, f"README.md's make targets table has no row for make {target}"


def _tracked_text_files() -> list[Path]:
    try:
        listed = subprocess.run(
            ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True, timeout=30
        ).stdout.split(b"\0")
    except (OSError, subprocess.SubprocessError):
        pytest.skip("not a git checkout")
    paths = [ROOT / name.decode() for name in listed if name]
    return [path for path in paths if path.is_file() and b"\0" not in path.read_bytes()[:4096]]


LOCAL_PATH = re.compile(r"/(Users|home)/[A-Za-z]")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")


def test_no_tracked_file_holds_a_local_path_or_an_email_address() -> None:
    found = []
    for path in _tracked_text_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        found += [f"{path.relative_to(ROOT)}: {m.group(0)}" for m in LOCAL_PATH.finditer(text)]
        found += [f"{path.relative_to(ROOT)}: {m.group(0)}" for m in EMAIL.finditer(text)]

    assert found == []


def test_no_tracked_file_mentions_the_local_working_notes() -> None:
    """The working agreement used while building this is local and never committed: a reader can't open it, so the
    code and docs cite ADR 0001's decisions and docs/assumptions.md ids instead."""
    notes = "CLAUDE" + ".md"  # spelled in two parts, so this file doesn't name it
    found = [
        str(path.relative_to(ROOT))
        for path in _tracked_text_files()
        if notes in path.read_text(encoding="utf-8", errors="replace")
    ]

    assert found == []


def test_the_readme_says_what_needs_createdb_and_links_the_problem_codes() -> None:
    assert "`make demo` also needs `CREATEDB`" in README
    assert "connecting to the `postgres` maintenance database" in README
    assert "(docs/api-notes.md#14-problem-codes-served)" in README
    assert "## 14. Problem codes (served)" in (ROOT / "docs" / "api-notes.md").read_text(encoding="utf-8")


def test_the_adr_fits_on_one_page() -> None:
    adr = (ROOT / "docs" / "adr" / "0001-schema-registry-and-clean-tables.md").read_text(encoding="utf-8")

    assert len(adr.split()) <= 600
