"""The public-test runner's small pieces: its arguments, the health probe, and messages without passwords."""

from __future__ import annotations

from scripts.run_public_tests import answers_healthz, database_name, free_port, split_arguments


def test_cycle_is_ours_and_every_other_argument_goes_to_pytest() -> None:
    assert split_arguments(["-k", "a or b", "--cycle", "-x"]) == (True, ["-k", "a or b", "-x"])
    assert split_arguments([]) == (False, [])


def test_nothing_listening_means_no_running_service() -> None:
    assert not answers_healthz(f"http://127.0.0.1:{free_port()}", timeout=0.5)


def test_only_http_urls_are_probed() -> None:
    assert not answers_healthz("file:///nonexistent")


def test_messages_name_the_database_without_its_password() -> None:
    assert database_name("postgresql://schoolsync:secret@localhost:5432/schoolsync_test") == "schoolsync_test"
