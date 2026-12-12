"""The contract as written: /openapi.yaml byte for byte, and Swagger UI on it at /docs. No key for either."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import ROOT


def test_openapi_yaml_is_the_contract_byte_for_byte(client: TestClient) -> None:
    response = client.get("/openapi.yaml")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/yaml"
    assert response.content == (ROOT / "openapi.yaml").read_bytes()
    assert client.get("/openapi.json").status_code == 404  # FastAPI's generated schema stays off


def test_docs_is_swagger_ui_reading_the_contract(client: TestClient) -> None:
    response = client.get("/docs")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "SwaggerUIBundle" in response.text
    assert "'/openapi.yaml'" in response.text
    assert "/openapi.json" not in response.text
    assert response.text.count("swagger-ui-dist@5.36.0/") == 2  # script and styles, both at the pinned release
