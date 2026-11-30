"""Tests for email confirmation redirect configuration and the public landing page."""

from base64 import b64encode
from hashlib import sha256

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from caresaar_api.config.settings import Settings, get_settings
from caresaar_api.routes.account import router
from caresaar_api.services.supabase_auth import SupabaseAuth, get_supabase_auth


@pytest.mark.parametrize(
    "redirect_url",
    [
        "http://example.test/confirmed",
        "https:///confirmed",
        "https://user@example.test/confirmed",
        "https://example.test/confirmed?next=elsewhere",
        "https://example.test/confirmed#fragment",
    ],
)
def test_sign_up_redirect_requires_a_plain_https_url(redirect_url: str) -> None:
    with pytest.raises(ValueError, match="SUPABASE_AUTH_REDIRECT_URL"):
        Settings(supabase_auth_redirect_url=redirect_url)


def test_confirmation_landing_is_public_and_does_not_reflect_callback_parameters() -> None:
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        result = client.get("/api/v1/auth/confirmed?error_description=synthetic-callback-value")

    assert result.status_code == 200
    assert result.headers["content-type"].startswith("text/html")
    assert result.headers["cache-control"] == "no-store"
    assert result.headers["referrer-policy"] == "no-referrer"
    assert "Return to the Caresaar app" in result.text
    assert "synthetic-callback-value" not in result.text
    script = result.text.split("<script>", 1)[1].split("</script>", 1)[0]
    script_hash = b64encode(sha256(script.encode()).digest()).decode("ascii")
    assert f"script-src 'sha256-{script_hash}'" in result.headers["content-security-policy"]


def test_refresh_rotates_the_session_through_supabase() -> None:
    def provider(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/auth/v1/token"
        assert request.url.params["grant_type"] == "refresh_token"
        if request.content != b'{"refresh_token":"synthetic-refresh"}':
            return httpx.Response(400, json={"message": "synthetic provider rejection"})
        return httpx.Response(200, json={
            "user": {"id": "e370e268-bd30-4e18-b956-b8acd9b66882", "role": "authenticated"},
            "access_token": "synthetic-access-new",
            "refresh_token": "synthetic-refresh-new",
        })

    settings = Settings(auth_mode="supabase", supabase_url="https://example.test", supabase_anon_key="test")
    auth = SupabaseAuth(settings, transport=httpx.MockTransport(provider))
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_supabase_auth] = lambda: auth
    with TestClient(app) as client:
        refreshed = client.post("/api/v1/auth/refresh", json={"refresh_token": "synthetic-refresh"})
        assert refreshed.status_code == 200
        assert refreshed.headers["cache-control"] == "no-store"
        assert refreshed.json()["refresh_token"] == "synthetic-refresh-new"
        invalid = client.post("/api/v1/auth/refresh", json={"refresh_token": "invalid-token"})
        assert invalid.status_code == 401
        assert "invalid-token" not in invalid.text
