"""Start the API: `python -m app` (what `make run` does).

Before starting the server it checks the settings and that the database is migrated, and stops with a one-line
message if not (assumption A27).
"""

from __future__ import annotations

import sys

import psycopg
import uvicorn
from pydantic import ValidationError

from app.config import get_settings
from app.db.migrations import SchemaNotCurrentError, ensure_schema_current
from app.logging import configure_logging


def main() -> int:
    try:
        settings = get_settings()
    except ValidationError as exc:
        missing = ", ".join(str(error["loc"][0]).upper() for error in exc.errors())
        sys.stderr.write(f"error: check these settings (see .env.example): {missing}\n")
        return 1
    configure_logging(settings.log_level)
    try:
        ensure_schema_current(settings.database_url)
    except SchemaNotCurrentError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1
    except psycopg.OperationalError as exc:
        sys.stderr.write(f"error: can't connect to DATABASE_URL: {exc}\n")
        return 1
    uvicorn.run(
        "app.main:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        log_config=None,  # app.logging already sends everything, uvicorn included, as JSON
        access_log=False,  # the request middleware writes the access line
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
