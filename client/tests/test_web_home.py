"""Exercise the same browser entry point and protected API that Compose publishes."""

import json
from html.parser import HTMLParser
from pathlib import Path

import pytest
from caresaar_api.config.settings import Settings, get_settings
from fastapi.testclient import TestClient

from caresaar.core.ui.strings import get_strings
from caresaar.web import app


class HomePage(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__()
        self.catalogs: dict[str, dict[str, str]] = {}
        self.resources: list[str] = []
        self.text: list[str] = []
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "body":
            self.catalogs = json.loads(attributes["data-catalogs"] or "")
        if tag in {"script", "link"}:
            self.resources.append(attributes.get("src") or attributes.get("href") or "")

    def handle_data(self, data: str) -> None:
        self.text.append(data.strip())


@pytest.mark.parametrize("lang", ["en", "hi"])
def test_keyless_browser_home(lang: str, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(app_env="production", auth_mode="supabase")
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
    with TestClient(app) as client:
        response = client.get("/" if lang == "en" else "/?lang=hi")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        page = HomePage(response.text)
        assert get_strings(lang)["care_routine"] in page.text
        assert get_strings(lang)["confirm_recording_consent"] in page.text
        assert get_strings(lang)["manual_transcript"] in page.text
        assert set(page.catalogs["en"]) == set(page.catalogs["hi"])
        assert "credentials are not set" in page.catalogs["en"]["speech_status"]
        assert {"/ui/home.css", "/ui/consultation.js"} == set(page.resources)
        for path in page.resources:
            assert client.get(path).status_code == 200
        assert client.get("/health").json()["integrations"]["llm"] == "unconfigured"
        assert client.get("/api/v1/patients/me", headers={"X-Dev-User-Id": "guest"}).status_code == 401


def test_configured_speech_never_exposes_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    credentials = tmp_path / "provider-credentials.json"
    credentials.write_text("{}", encoding="utf-8")
    settings = Settings(
        google_cloud_project_id="synthetic-project", google_application_credentials=str(credentials),
        llm_api_key="test-only-secret",
    )
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
    with TestClient(app) as client:
        response = client.get("/")
    assert "signed-in Android app" in HomePage(response.text).catalogs["en"]["speech_status"]
    assert all(value not in response.text for value in (
        settings.google_cloud_project_id, settings.google_application_credentials, settings.llm_api_key,
    ))
