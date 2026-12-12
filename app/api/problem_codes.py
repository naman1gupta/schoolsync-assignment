"""Every problem code the API answers with: one registry, so a code's status and title never drift between raise sites.

A problem's `type` is https://schoolsync.dev/problems/<code>. RFC 9457 asks that a type's title not change from
occurrence to occurrence, so the title lives here, not at the raise site. The raise site gives the `detail`: what went
wrong this time and what to do next. `next_step` is the detail when a raise site has nothing more specific to say.

docs/api-notes.md (section 14) lists this table; tests/unit/test_problems.py proves the two agree, that every
Problem raised in app/ uses a code from here, and that every code here is used.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class ProblemCode:
    code: str
    status: int | None  # None: the framework's status, passed when raised (http_error only)
    title: str
    next_step: str


_CODES = (
    ProblemCode(
        "unauthorized",
        401,
        "Missing or unknown API key",
        "Send your school group's API key in the X-Api-Key header.",
    ),
    ProblemCode(
        "not_found",
        404,
        "Not found",
        "Nothing exists at this path. Check the path against the API reference.",
    ),
    ProblemCode(
        "method_not_allowed",
        405,
        "Method not allowed",
        "Use one of the methods the Allow header lists.",
    ),
    ProblemCode(
        "already_approved",
        409,
        "Suggestion already approved",
        "To change the design, send a new suggestion.",
    ),
    ProblemCode(
        "approval_blocked",
        409,
        "Data checks still fail",
        "Change the overrides (or fix the data) so the data checks in result pass, then approve again.",
    ),
    ProblemCode(
        "not_built",
        409,
        "Not built",
        "Build the version with POST .../builds, wait for the job to succeed, then try again.",
    ),
    ProblemCode(
        "suggestion_changed",
        409,
        "Suggestion changed",
        "Read the suggestion again, then approve it again.",
    ),
    ProblemCode(
        "body_too_large",
        413,
        "Request body too large",
        "Send a smaller body.",
    ),
    ProblemCode(
        "invalid_approval",
        422,
        "Invalid approval",
        "Fix the fields listed in errors and approve again.",
    ),
    ProblemCode(
        "invalid_cursor",
        422,
        "Invalid cursor",
        "Send the next_cursor of the previous page unchanged, or leave cursor out to start from the first page.",
    ),
    ProblemCode(
        "invalid_join",
        422,
        "Invalid join",
        "Name a column with the same meaning and type on both sides, then check again.",
    ),
    ProblemCode(
        "invalid_request",
        422,
        "Invalid request",
        "Fix the fields listed in errors and send the request again.",
    ),
    ProblemCode(
        "invalid_suggestion",
        422,
        "Invalid suggestion",
        "Fix the fields listed in errors and send the suggestion again.",
    ),
    ProblemCode(
        "internal_error",
        500,
        "Internal server error",
        "Something went wrong on our side. Try again; if it keeps failing, report the request_id.",
    ),
    ProblemCode(
        "database_unavailable",
        503,
        "Database unavailable",
        "The service can't reach its database. Try again shortly.",
    ),
    ProblemCode(
        "http_error",
        None,
        "Request failed",
        "The framework refused the request before it reached the service. Check the request against the API reference.",
    ),
)

PROBLEM_CODES: Mapping[str, ProblemCode] = {entry.code: entry for entry in _CODES}
