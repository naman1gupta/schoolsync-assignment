# SchoolSync. On a machine with only Python 3.11+ and PostgreSQL 16:
#   make setup migrate seed run    starts the API on http://localhost:8000
#   make test                      runs our tests, then tests/public
#
# Settings come from real environment variables first, then .env (optional; see .env.example), then defaults.
# This Makefile never reads .env itself: `-include .env` would override variables the caller set. The app reads
# .env through pydantic-settings; the seed loader runs through scripts/dotenv_run.py, which never overrides.

.DEFAULT_GOAL := help
.PHONY: help setup migrate reset-db seed run test test-cycle coverage lint bench demo

VENV        := .venv
PY          := $(VENV)/bin/python
# Load .env underneath the real environment, then run the command.
WITH_ENV    := $(PY) -m scripts.dotenv_run --
# Not TERM: that is the terminal's own variable (e.g. xterm-256color).
SEED_TERM   ?= 1
PYTEST_ARGS ?=
PYTHON      ?=

help:  ## list the targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | sed -e 's/:.*## /|/' | awk -F'|' '{ printf "  %-11s %s\n", $$1, $$2 }'

setup:  ## create .venv with the first Python >= 3.11 (PYTHON, python3.13, 3.12, 3.11, python3); install pinned deps
	@set -e; \
	is_new_enough() { "$$1" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; }; \
	if [ -x "$(PY)" ] && is_new_enough "$(PY)"; then \
		echo "Reusing $(VENV) ($$($(PY) --version))"; \
	else \
		found=""; \
		for candidate in $(PYTHON) python3.13 python3.12 python3.11 python3; do \
			if command -v "$$candidate" >/dev/null 2>&1 && is_new_enough "$$candidate"; then found="$$candidate"; break; fi; \
		done; \
		if [ -z "$$found" ]; then \
			echo "error: no Python 3.11 or newer found (tried: $(strip $(PYTHON) python3.13 python3.12 python3.11 python3))." >&2; \
			echo "       Install one, or name it: make setup PYTHON=/path/to/python3.11" >&2; \
			exit 1; \
		fi; \
		echo "Creating $(VENV) with $$found ($$("$$found" --version))"; \
		"$$found" -m venv --clear "$(VENV)"; \
	fi; \
	"$(PY)" -m pip install --disable-pip-version-check --quiet --upgrade pip; \
	"$(PY)" -m pip install --disable-pip-version-check --quiet -r requirements-dev.txt; \
	echo "Ready: $(VENV) has $$($(PY) --version). Next: make migrate seed run"

migrate:  ## bring the database at DATABASE_URL to the latest migration
	$(PY) -m alembic upgrade head

reset-db:  ## wipe everything the service owns in DATABASE_URL (versions, suggestions, jobs, clean tables); keep raw rows
	$(PY) -m scripts.reset_db

seed:  ## load raw rows into DATABASE_URL (term 1; SEED_TERM=2 loads term 2)
	$(WITH_ENV) $(PY) seed/load_seed.py --term $(SEED_TERM)

run:  ## start the API on HOST:PORT (default 127.0.0.1:8000); refuses a database that is not migrated
	$(PY) -m app

test:  ## our unit, golden, db and api tests on TEST_DATABASE_URL, then tests/public (PYTEST_ARGS goes to both)
	$(PY) -m pytest $(PYTEST_ARGS)
	$(PY) -m scripts.run_public_tests $(PYTEST_ARGS)

test-cycle:  ## tests/public on a fresh TEST_DATABASE_URL through the school year: term 1, then term 2
	$(PY) -m scripts.run_public_tests --cycle $(PYTEST_ARGS)

coverage:  ## the unit tests alone, with branch coverage of app/domain (must stay at 100%)
	$(PY) -m pytest tests/unit --cov=app.domain --cov-report=term-missing --cov-fail-under=100 $(PYTEST_ARGS)

lint:  ## ruff (lint and format check) and mypy
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .
	$(PY) -m mypy

bench:  ## time a full build of GV attendance (250,000 rows)
	$(PY) -m scripts.bench_build

demo:  ## every seed trap caught, term 1 then term 2, on a throwaway database (schoolsync_demo); writes docs/demo-output.md
	$(PY) -m scripts.demo_suggestions
