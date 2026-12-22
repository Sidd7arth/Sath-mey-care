"""Tests for the backend /health endpoint and safe error handling."""

from __future__ import annotations

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from caresaar_api.app import create_app
from caresaar_api.config.settings import Settings, load_settings


def test_health_endpoint_returns_ok_without_leaking_secrets() -> None:
    settings = Settings(
        app_env="development",
        auth_mode="dev_local",
        supabase_url="https://example.supabase.co",
        supabase_service_role_key="super-secret-service-role",
        llm_api_key="super-secret-llm-key",
        whatsapp_access_token="super-secret-whatsapp-token",
    )
    app = create_app(settings)
    client = TestClient(app)

    response = client.get("/health", headers={"X-Request-ID": "test-req-123"})
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "test-req-123"

    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "caresaar-api"
    assert body["environment"] == "development"
    assert body["auth_mode"] == "dev_local"
    assert body["integrations"]["supabase"] == "configured"
    assert body["integrations"]["llm"] == "configured"
    assert body["integrations"]["whatsapp"] == "unconfigured"
    assert body["integrations"]["medicine_search"] == "demo_mode"

    raw_text = response.text
    assert "super-secret" not in raw_text
    assert "service-role" not in raw_text


def test_unhandled_error_returns_safe_error_payload() -> None:
    app = create_app(Settings())
    router = APIRouter()

    @router.get("/boom")
    async def boom() -> dict[str, str]:
        raise RuntimeError("sensitive internal detail: token=secret123")

    app.include_router(router)
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/boom")
    assert response.status_code == 500
    body = response.json()
    assert body["code"] == "internal_error"
    assert body["diagnostic_id"]
    assert "secret123" not in response.text


@pytest.mark.parametrize(
    ("environment", "mode", "message"),
    [
        ("prodution", "supabase", "APP_ENV must be"),
        ("development", "local", "AUTH_MODE must be"),
        ("staging", "dev_local", "requires APP_ENV=development"),
    ],
)
def test_settings_fail_closed_on_unsafe_modes(
    monkeypatch: pytest.MonkeyPatch,
    environment: str,
    mode: str,
    message: str,
) -> None:
    monkeypatch.setenv("APP_ENV", environment)
    monkeypatch.setenv("AUTH_MODE", mode)
    with pytest.raises(ValueError, match=message):
        load_settings()
