"""Tests for backend announcement builder, phrase hashing, and Google Cloud TTS adapter."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from caresaar_api.app import create_app
from caresaar_api.config.settings import Settings
from caresaar_api.repositories.consultation_repo import BackendStateRepository
from caresaar_api.services.extraction.llm_adapter import ExtractionInput, RawExtractionResult
from caresaar_api.services.speech.google_tts_adapter import GoogleTtsAdapter
from caresaar_api.services.speech.tts_service import (
    build_neutral_announcement,
    compute_phrase_hash,
)
from caresaar_api.services.storage.audio_storage import PrivateAudioStorage


class _OneMedLlm:
    async def extract(self, data: ExtractionInput) -> RawExtractionResult:
        return RawExtractionResult(
            raw_payload={
                "schema_version": "1.0",
                "language": "hi-IN",
                "medications": [
                    {
                        "name": "Metformin",
                        "strength": "500 mg",
                        "formulation": "tablet",
                        "dose_instruction": "1 tablet",
                        "frequency": "once_daily",
                        "times": ["20:30"],
                        "food_instruction": "after_food",
                        "duration_days": 10,
                        "source_quotes": ["Metformin 500 mg after dinner"],
                        "confidence": 0.95,
                        "needs_review": False,
                        "missing_fields": [],
                    }
                ],
                "appointments": [],
                "tests": [],
                "lifestyle_instructions": [],
                "global_warnings": [],
            },
            provider_name="stub",
            model_name="stub",
        )


def test_neutral_announcement_and_phrase_hash() -> None:
    en = build_neutral_announcement(
        patient_name="Ramesh",
        medicine_name="Metformin",
        strength="500 mg",
        formulation="tablet",
        food_instruction="after_food",
        local_time="20:30",
        language="en-IN",
    )
    hi = build_neutral_announcement(
        patient_name="Ramesh",
        medicine_name="Metformin",
        strength="500 mg",
        formulation="tablet",
        food_instruction="after_food",
        local_time="20:30",
        language="hi-IN",
    )
    assert "Metformin 500 mg tablet after food" in en
    assert "खाना खाने के बाद" in hi
    assert compute_phrase_hash(hi, "hi-IN", 1) == compute_phrase_hash(hi, "hi-IN", 1)
    assert compute_phrase_hash(hi, "hi-IN", 1) != compute_phrase_hash(hi, "hi-IN", 2)


def test_tts_endpoint_synthesizes_and_handles_unavailable(tmp_path: Path) -> None:
    captured_body: dict[str, object] = {}

    def tts_handler(req: httpx.Request) -> httpx.Response:
        captured_body.update(json.loads(req.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={"audioContent": base64.b64encode(b"FAKE-MP3-BYTES").decode("ascii")},
        )

    settings = Settings(app_env="development", auth_mode="dev_local", google_cloud_project_id="p")
    app = create_app(
        settings=settings,
        repo=BackendStateRepository(tmp_path / "tts.db"),
        audio_storage=PrivateAudioStorage(tmp_path / "audio"),
        llm_provider=_OneMedLlm(),
        tts_provider=GoogleTtsAdapter(
            settings=settings,
            transport=httpx.MockTransport(tts_handler),
            access_token_override="tok",
        ),
    )
    client = TestClient(app)
    headers = {"Authorization": "Bearer dev:owner-1"}

    pid = client.post("/api/v1/patients", headers=headers, json={"display_name": "Ramesh"}).json()["id"]
    cid = client.post("/api/v1/consultations", headers=headers, json={"patient_id": pid}).json()["id"]
    client.patch(
        f"/api/v1/consultations/{cid}/transcript",
        headers=headers,
        json={"transcript_text": "Metformin 500 mg after dinner"},
    )
    ext = client.post(f"/api/v1/consultations/{cid}/extract", headers=headers).json()
    conf = client.post(
        f"/api/v1/prescriptions/{ext['prescription_id']}/confirm",
        headers=headers,
        json={
            "confirmed_by": "Ananya",
            "medications": [
                {
                    "medication_id": ext["medications"][0]["id"],
                    "name": "Metformin",
                    "strength": "500 mg",
                    "formulation": "tablet",
                    "dose_instruction": "1 tablet",
                    "frequency": "once_daily",
                    "local_times": ["20:30"],
                    "food_instruction": "after_food",
                    "start_date": "2026-11-30",
                    "end_date": "2026-12-02",
                    "timezone": "Asia/Kolkata",
                }
            ],
        },
    ).json()
    sched_id = conf["schedules"][0]["id"]

    tts_res = client.post(
        f"/api/v1/schedules/{sched_id}/tts",
        headers=headers,
        json={"local_time": "20:30", "language": "hi-IN"},
    )
    assert tts_res.status_code == 200
    body = tts_res.json()
    assert body["available"] is True
    assert base64.b64decode(body["audio_base64"]) == b"FAKE-MP3-BYTES"
    assert captured_body["voice"]["languageCode"] == "hi-IN"  # type: ignore[index]

    # Unauthorized user gets 403
    assert (
        client.post(
            f"/api/v1/schedules/{sched_id}/tts",
            headers={"Authorization": "Bearer dev:other"},
            json={"local_time": "20:30", "language": "hi-IN"},
        ).status_code
        == 403
    )


def test_demo_fixture_requires_development_actor_and_speaks_only_practice_text(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    wire_id = "2e2a6e67-67bb-48cd-972f-11c11d7b6fb2"
    settings = Settings(app_env="development", auth_mode="dev_local")
    path = f"/api/v1/schedules/{wire_id}/tts"
    body = {"local_time": "15:49", "language": "en-IN"}
    headers = {"Authorization": "Bearer dev:reminder-demo"}
    for env in ("development", "staging"):
        app = create_app(
            settings=replace(settings, app_env=env),
            repo=BackendStateRepository(tmp_path / f"{env}.db"),
            audio_storage=PrivateAudioStorage(tmp_path / "audio"),
            tts_provider=GoogleTtsAdapter(settings=Settings()),
        )
        with TestClient(app) as client:
            if env == "staging":
                assert client.post(path, headers=headers, json=body).status_code == 503
                continue
            assert client.post(path, json=body).status_code == 401
            assert (
                client.post(
                    path, headers={"Authorization": "Bearer dev:other"}, json=body
                ).status_code
                == 404
            )
            response = client.post(path, headers=headers, json=body)
            assert response.status_code == 200
            data = response.json()
            assert data["available"] is False
            assert data["error_code"] == "tts_unconfigured"
            assert data["local_time"] == "15:49" and data["schedule_version"] == 1
            assert data["announcement_text"] == (
                "Reminder for DEMO at 15:49. DEMO Medicine. Practice reminder only. No medicine is needed."
            )
            assert (
                client.post(path, headers=headers, json={**body, "local_time": "now"}).status_code
                == 422
            )
