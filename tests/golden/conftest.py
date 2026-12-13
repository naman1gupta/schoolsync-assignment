from __future__ import annotations

import pytest

from app.domain.checks import RawRow
from tests.golden.seed import raw_rows

Rows = dict[tuple[str, str], list[RawRow]]


@pytest.fixture(scope="session")
def term1() -> Rows:
    """The term 1 seed, as raw_records holds it after `make seed`."""
    return raw_rows([1])


@pytest.fixture(scope="session")
def term1_and_2() -> Rows:
    """Term 1 plus term 2, as raw_records holds it after `make seed` and `make seed SEED_TERM=2`."""
    return raw_rows([1, 2])
