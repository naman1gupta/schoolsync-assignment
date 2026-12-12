"""Send every term 1 and term 2 suggestion to the running service and print each decision and failing check.

Suggestions arrive in a later phase. Until then this script says so and exits with status 2, so `make demo`
fails loudly instead of printing nothing.
"""

from __future__ import annotations

import sys


def main() -> int:
    print("demo_suggestions: suggestions are not implemented yet; this demo arrives with them.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
