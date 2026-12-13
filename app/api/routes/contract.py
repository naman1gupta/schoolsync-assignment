"""The contract as written: GET /openapi.yaml and GET /docs. Neither needs a key (docs/api-notes.md, note 9).

FastAPI's generated /openapi.json stays off (app/main.py): it would be a second contract, derived from the code,
differing from openapi.yaml in small ways. These routes serve the file the brief defines instead.
"""

from __future__ import annotations

from functools import cache

from fastapi import APIRouter, Request
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, Response

from app.config import ROOT

CONTRACT_PATH = ROOT / "openapi.yaml"
CONTRACT_MEDIA_TYPE = "application/yaml"  # RFC 9512
# An exact release, so /docs can't change under us when Swagger UI publishes a new one.
SWAGGER_UI_VERSION = "5.36.0"
SWAGGER_UI_CDN = f"https://cdn.jsdelivr.net/npm/swagger-ui-dist@{SWAGGER_UI_VERSION}"

router = APIRouter()


@cache
def contract() -> bytes:
    return CONTRACT_PATH.read_bytes()


@router.get("/openapi.yaml", include_in_schema=False)
def openapi_yaml() -> Response:
    """openapi.yaml, byte for byte."""
    return Response(contract(), media_type=CONTRACT_MEDIA_TYPE)


@router.get("/docs", include_in_schema=False)
def docs(request: Request) -> HTMLResponse:
    """Swagger UI reading /openapi.yaml.

    Swagger UI's script and styles load from a CDN, at a pinned release, in the reader's browser: /docs needs
    internet access, /openapi.yaml does not, and the service itself makes no outbound request. The contract's URL keeps
    any root_path, so the page also works behind a proxy prefix.
    """
    root_path = request.scope.get("root_path", "")
    return get_swagger_ui_html(
        openapi_url=f"{root_path}/openapi.yaml",
        title="SchoolSync API",
        swagger_js_url=f"{SWAGGER_UI_CDN}/swagger-ui-bundle.js",
        swagger_css_url=f"{SWAGGER_UI_CDN}/swagger-ui.css",
        swagger_favicon_url="data:,",  # no third-party favicon
    )
