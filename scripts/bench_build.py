"""Time a full build of Green Valley attendance (250,000 rows) against the running service.

Builds arrive in a later phase. Until then this script says so and exits with status 2, so `make bench`
fails loudly instead of pretending to measure something.
"""

from __future__ import annotations

import sys


def main() -> int:
    print("bench_build: builds are not implemented yet; this benchmark arrives with them.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
