"""Integration and unit tests for consultation upload, authorization, and Google STT adapter."""

from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import struct
import wave
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from google.oauth2.credentials import Credentials

from caresaar_api.app import create_app
from caresaar_api.config.settings import Settings
from caresaar_api.repositories.consultation_repo import BackendStateRepository
from caresaar_api.schemas.contracts import TranscriptionStatus
from caresaar_api.services.storage.audio_storage import PrivateAudioStorage
from caresaar_api.services.transcription.google_stt_adapter import (
    GoogleSttAdapter,
    TranscriptionInput,
)


def _build_wav_bytes(duration_seconds: float = 0.5, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    frame_count = int(duration_seconds * sample_rate)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack("<" + "h" * frame_count, *([0] * frame_count)))
    return buf.getvalue()


def _make_app(
    tmp_path: Path,
    stt_handler: object | None = None,
    token_override: str | None = "fake-google-token",
) -> tuple[TestClient, PrivateAudioStorage]:
    settings = Settings(
        app_env="development",
        auth_mode="dev_local",
        google_cloud_project_id="test-project" if token_override else "",
    )
    repo = BackendStateRepository(tmp_path / "backend.db")
    storage = PrivateAudioStorage(tmp_path / "audio")
    transport = httpx.MockTransport(stt_handler) if stt_handler is not None else None  # type: ignore[arg-type]
    stt = GoogleSttAdapter(
        settings=settings,
        transport=transport,
        access_token_override=token_override,
    )
    app = create_app(settings=settings, repo=repo, audio_storage=storage, stt_provider=stt)
    return TestClient(app), storage


def test_stt_uses_the_local_credentials_quota_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adc_path = tmp_path / "application_default_credentials.json"
    adc_path.write_text(json.dumps({
        "type": "authorized_user",
        "client_id": "synthetic-id",
        "client_secret": "synthetic-secret",
        "refresh_token": "synthetic-refresh-token",
        "quota_project_id": "test-quota-project",
    }))

    def refresh(credentials: Credentials, _request: object) -> None:
        credentials.token = "synthetic-access-token"

    def recognize(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer synthetic-access-token"
        assert request.headers["x-goog-user-project"] == "test-quota-project"
        return httpx.Response(403, json={"error": {"status": "PERMISSION_DENIED"}})

    monkeypatch.setattr(Credentials, "refresh", refresh)
    adapter = GoogleSttAdapter(
        settings=Settings(
            google_cloud_project_id="test-quota-project",
            google_application_credentials=str(adc_path),
        ),
        transport=httpx.MockTransport(recognize),
    )
    result = asyncio.run(adapter.transcribe(TranscriptionInput(_build_wav_bytes(), "LINEAR16", 16000)))
    assert result.status == TranscriptionStatus.UNAVAILABLE
    assert result.error_code == "stt_access_denied"
    assert result.transcript_text is None


def test_consultation_upload_stt_and_edit_happy_path(tmp_path: Path) -> None:
    captured_stt_payload: dict[str, object] = {}

    def stt_handler(request: httpx.Request) -> httpx.Response:
        captured_stt_payload.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "languageCode": "hi-IN",
                        "alternatives": [
                            {"transcript": "Metformin 500 mg raat ko khane ke baad leni hai."}
                        ],
                    }
                ]
            },
        )

    client, storage = _make_app(tmp_path, stt_handler=stt_handler)
    headers = {"Authorization": "Bearer dev:patient-owner-1"}

    pat_resp = client.post(
        "/api/v1/patients",
        headers=headers,
        json={"display_name": "Ramesh Sharma", "preferred_language": "hi", "timezone": "Asia/Kolkata"},
    )
    assert pat_resp.status_code == 201
    patient_id = pat_resp.json()["id"]

    consult_resp = client.post(
        "/api/v1/consultations",
        headers=headers,
        json={"patient_id": patient_id, "language_hint": "hi-IN"},
    )
    assert consult_resp.status_code == 201
    consult_id = consult_resp.json()["id"]

    wav_bytes = _build_wav_bytes(duration_seconds=0.4)
    upload_resp = client.post(
        f"/api/v1/consultations/{consult_id}/audio",
        headers=headers,
        files={"file": ("visit.wav", wav_bytes, "audio/wav")},
    )
    assert upload_resp.status_code == 200
    assert upload_resp.json()["encoding"] == "LINEAR16"
    assert len(list(storage.root_dir.glob("*"))) == 1

    stt_resp = client.post(f"/api/v1/consultations/{consult_id}/transcribe", headers=headers)
    assert stt_resp.status_code == 200
    assert "Metformin 500 mg" in stt_resp.json()["transcript_text"]
    assert stt_resp.json()["detected_language"] == "hi-IN"
    assert captured_stt_payload["config"]["languageCode"] == "hi-IN"  # type: ignore[index]
    assert "en-IN" in captured_stt_payload["config"]["alternativeLanguageCodes"]  # type: ignore[index]
    captured_stt_payload.clear()
    replay = client.post(f"/api/v1/consultations/{consult_id}/transcribe", headers=headers)
    assert replay.json() == stt_resp.json()
    assert not captured_stt_payload

    patch_resp = client.patch(
        f"/api/v1/consultations/{consult_id}/transcript",
        headers=headers,
        json={"transcript_text": "Metformin 500 mg tablet raat ko khane ke baad."},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["edited_by_user"] is True

    get_resp = client.get(f"/api/v1/consultations/{consult_id}/transcript", headers=headers)
    assert get_resp.status_code == 200
    assert "tablet" in get_resp.json()["transcript_text"]
    assert get_resp.json()["original_transcript_text"] == stt_resp.json()["transcript_text"]

    repeated = client.post(f"/api/v1/consultations/{consult_id}/transcribe", headers=headers)
    assert repeated.status_code == 409
    saved = client.get(f"/api/v1/consultations/{consult_id}/transcript", headers=headers)
    assert saved.json() == get_resp.json()


def test_authorization_blocks_other_user_access(tmp_path: Path) -> None:
    client, _ = _make_app(tmp_path)
    owner_headers = {"Authorization": "Bearer dev:owner-a"}
    other_headers = {"Authorization": "Bearer dev:intruder-b"}

    pat_resp = client.post(
        "/api/v1/patients",
        headers=owner_headers,
        json={"display_name": "Ramesh", "preferred_language": "en"},
    )
    patient_id = pat_resp.json()["id"]

    forbidden_consult = client.post(
        "/api/v1/consultations",
        headers=other_headers,
        json={"patient_id": patient_id, "language_hint": "en-IN"},
    )
    assert forbidden_consult.status_code == 403


def test_consultation_creation_replays_the_same_patient_request(tmp_path: Path) -> None:
    client, _ = _make_app(tmp_path)
    owner = {"Authorization": "Bearer dev:request-owner"}
    patient = client.post("/api/v1/patients", headers=owner, json={"display_name": "Synthetic"}).json()
    payload = {"patient_id": patient["id"], "request_id": "a1210000-0000-4000-8000-000000000099"}
    first = client.post("/api/v1/consultations", headers=owner, json=payload)
    assert first.status_code == 201
    replay = client.post("/api/v1/consultations", headers=owner, json=payload)
    assert replay.status_code == 201
    assert replay.json() == first.json()
    assert first.json()["id"] == payload["request_id"]
    changed = client.post("/api/v1/consultations", headers=owner, json={**payload, "language_hint": "en-IN"})
    assert changed.status_code == 409


def test_upgrade_preserves_the_original_of_an_edited_part_one_transcript(tmp_path: Path) -> None:
    client, _ = _make_app(tmp_path, token_override=None)
    owner = {"Authorization": "Bearer dev:migration-owner"}
    patient = client.post("/api/v1/patients", headers=owner, json={"display_name": "Synthetic"}).json()
    consultation = client.post("/api/v1/consultations", headers=owner, json={"patient_id": patient["id"]}).json()
    consultation_id = consultation["id"]
    route = f"/api/v1/consultations/{consultation_id}/transcript"
    client.patch(route, headers=owner, json={"transcript_text": "Reviewed text"}).raise_for_status()
    with sqlite3.connect(tmp_path / "backend.db") as db:
        db.execute(
            "INSERT INTO consultation_original_transcripts VALUES (?, ?)",
            (consultation_id, "Original text"),
        )
    upgraded = BackendStateRepository(tmp_path / "backend.db")
    try:
        record = upgraded.get_consultation_for_actor(consultation_id, "migration-owner")
        assert record.original_transcript_text == "Original text"
        assert record.transcript_text == "Reviewed text"
    finally:
        upgraded.close()


def test_transcript_history_pages_completed_consultations_for_the_authorized_patient(tmp_path: Path) -> None:
    client, _ = _make_app(tmp_path, token_override=None)
    owner = {"Authorization": "Bearer dev:history-owner"}
    stranger = {"Authorization": "Bearer dev:history-stranger"}
    patient = client.post("/api/v1/patients", headers=owner, json={"display_name": "Synthetic"})
    patient.raise_for_status()
    patient_id = patient.json()["id"]

    ids = []
    for day in (1, 2, 3):
        consultation = client.post("/api/v1/consultations", headers=owner, json={
            "patient_id": patient_id, "recorded_at": f"2026-11-0{day}T12:00:00Z",
        })
        consultation.raise_for_status()
        ids.append(consultation.json()["id"])
        if day < 3:
            client.patch(f"/api/v1/consultations/{ids[-1]}/transcript", headers=owner, json={
                "transcript_text": "Synthetic transcript",
            }).raise_for_status()

    route = f"/api/v1/patients/{patient_id}/transcripts"
    first = client.get(route, headers=owner, params={"limit": 1})
    first.raise_for_status()
    assert first.headers["cache-control"] == "private, no-store"
    assert first.json()["items"] == [{"consultation_id": ids[1], "recorded_at": "2026-11-02T12:00:00Z"}]
    assert first.json()["next_offset"] == 1
    second = client.get(route, headers=owner, params={"limit": 1, "offset": 1}).json()
    assert second["items"][0]["consultation_id"] == ids[0]
    assert second["next_offset"] is None
    assert client.get(route, headers=stranger).status_code == 403


def test_upload_validation_rejects_bad_audio(tmp_path: Path) -> None:
    client, _ = _make_app(tmp_path)
    headers = {"Authorization": "Bearer dev:owner-1"}
    patient_id = client.post(
        "/api/v1/patients",
        headers=headers,
        json={"display_name": "Ramesh"},
    ).json()["id"]
    consult_id = client.post(
        "/api/v1/consultations",
        headers=headers,
        json={"patient_id": patient_id},
    ).json()["id"]

    # Unsupported MIME/extension
    bad_type = client.post(
        f"/api/v1/consultations/{consult_id}/audio",
        headers=headers,
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert bad_type.status_code == 415

    # Malformed WAV
    bad_wav = client.post(
        f"/api/v1/consultations/{consult_id}/audio",
        headers=headers,
        files={"file": ("broken.wav", b"not-a-wav", "audio/wav")},
    )
    assert bad_wav.status_code == 400

    # Over 60s WAV
    long_wav = _build_wav_bytes(duration_seconds=61.0, sample_rate=8000)
    too_long = client.post(
        f"/api/v1/consultations/{consult_id}/audio",
        headers=headers,
        files={"file": ("long.wav", long_wav, "audio/wav")},
    )
    assert too_long.status_code == 422

    truncated = client.post(
        f"/api/v1/consultations/{consult_id}/audio", headers=headers,
        files={"file": ("truncated.wav", _build_wav_bytes(0.4)[:-2], "audio/wav")},
    )
    assert truncated.status_code == 400

    too_large = client.post(
        f"/api/v1/consultations/{consult_id}/audio", headers=headers,
        files={"file": ("large.wav", b"\0" * (11 * 1024 * 1024), "audio/wav")},
    )
    assert too_large.status_code == 413


def test_stt_error_states_are_never_fabricated(tmp_path: Path) -> None:
    # 1. Unconfigured credentials -> 503
    unconfigured_client, _ = _make_app(tmp_path / "u", stt_handler=None, token_override=None)
    headers = {"Authorization": "Bearer dev:owner-1"}
    pat_id = unconfigured_client.post("/api/v1/patients", headers=headers, json={"display_name": "A"}).json()["id"]
    c_id = unconfigured_client.post("/api/v1/consultations", headers=headers, json={"patient_id": pat_id}).json()["id"]
    unconfigured_client.post(
        f"/api/v1/consultations/{c_id}/audio",
        headers=headers,
        files={"file": ("a.wav", _build_wav_bytes(0.2), "audio/wav")},
    )
    res_503 = unconfigured_client.post(f"/api/v1/consultations/{c_id}/transcribe", headers=headers)
    assert res_503.status_code == 503

    # 2. Timeout -> 504
    def timeout_handler(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    timeout_client, _ = _make_app(tmp_path / "t", stt_handler=timeout_handler)
    pat_t = timeout_client.post("/api/v1/patients", headers=headers, json={"display_name": "B"}).json()["id"]
    c_t = timeout_client.post("/api/v1/consultations", headers=headers, json={"patient_id": pat_t}).json()["id"]
    timeout_client.post(
        f"/api/v1/consultations/{c_t}/audio",
        headers=headers,
        files={"file": ("b.wav", _build_wav_bytes(0.2), "audio/wav")},
    )
    res_504 = timeout_client.post(f"/api/v1/consultations/{c_t}/transcribe", headers=headers)
    assert res_504.status_code == 504

    # 3. Empty transcript -> 422
    def empty_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": []})

    empty_client, _ = _make_app(tmp_path / "e", stt_handler=empty_handler)
    pat_e = empty_client.post("/api/v1/patients", headers=headers, json={"display_name": "C"}).json()["id"]
    c_e = empty_client.post("/api/v1/consultations", headers=headers, json={"patient_id": pat_e}).json()["id"]
    empty_client.post(
        f"/api/v1/consultations/{c_e}/audio",
        headers=headers,
        files={"file": ("c.wav", _build_wav_bytes(0.2), "audio/wav")},
    )
    res_422 = empty_client.post(f"/api/v1/consultations/{c_e}/transcribe", headers=headers)
    assert res_422.status_code == 422


def test_stt_handles_a_malformed_provider_response() -> None:
    adapter = GoogleSttAdapter(
        Settings(), httpx.MockTransport(lambda _: httpx.Response(200, json={"results": [None]})),
        access_token_override="synthetic-test-token",
    )
    result = asyncio.run(adapter.transcribe(TranscriptionInput(_build_wav_bytes(), "LINEAR16", 16000)))
    assert result.status == TranscriptionStatus.FAILED
    assert result.transcript_text is None
    assert result.error_code == "stt_invalid_response"
