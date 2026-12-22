"""Tests for LLM structured extraction, medical safety guards, confirmation, and audit logs."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from google import genai
from google.genai import errors

from caresaar_api.app import create_app
from caresaar_api.config.settings import Settings
from caresaar_api.repositories.consultation_repo import BackendStateRepository
from caresaar_api.schemas.contracts import ExtractionPayload
from caresaar_api.services.extraction.extraction_schema import validate_extraction_output
from caresaar_api.services.extraction.llm_adapter import (
    ExtractionInput,
    GeminiLlmAdapter,
    LanguageModelProvider,
    LlmProviderError,
    OpenAICompatibleLlmAdapter,
    RawExtractionResult,
    clean_schema_for_gemini,
)
from caresaar_api.services.storage.audio_storage import PrivateAudioStorage


class StubLlmProvider:
    def __init__(self, payload: dict[str, Any] | Exception) -> None:
        self._payload = payload

    async def extract(self, data: ExtractionInput) -> RawExtractionResult:
        if isinstance(self._payload, Exception):
            raise self._payload
        return RawExtractionResult(
            raw_payload=self._payload,
            provider_name="stub_llm",
            model_name="stub-model",
        )


def _setup_client(tmp_path: Path, provider: LanguageModelProvider) -> tuple[TestClient, BackendStateRepository]:
    settings = Settings(app_env="development", auth_mode="dev_local")
    repo = BackendStateRepository(tmp_path / "rx.db")
    storage = PrivateAudioStorage(tmp_path / "audio")
    app = create_app(settings=settings, repo=repo, audio_storage=storage, llm_provider=provider)
    return TestClient(app), repo


def test_safety_validator_flags_missing_fields_and_ungrounded_quotes() -> None:
    transcript = "Take Metformin after dinner."
    validated = validate_extraction_output(
        {
            "schema_version": "1.0",
            "language": "en-IN",
            "medications": [
                {
                    "name": "Metformin",
                    "strength": None,
                    "formulation": None,
                    "dose_instruction": None,
                    "frequency": None,
                    "times": [],
                    "food_instruction": "after_food",
                    "duration_days": None,
                    "source_quotes": ["Take Metformin after dinner.", "An invented quote."],
                    "confidence": 0.94,
                    "needs_review": False,
                    "missing_fields": [],
                }
            ],
        },
        transcript,
    )
    med = validated.medications[0]
    assert med.needs_review is True
    assert "strength" in med.missing_fields
    assert "duration_days" in med.missing_fields
    assert "times" in med.missing_fields
    assert "source_quotes" in med.missing_fields
    assert med.source_quotes == ["Take Metformin after dinner."]


def test_malformed_llm_json_is_rejected() -> None:
    with pytest.raises(ValueError):
        validate_extraction_output("{not valid json", "sample transcript")


def test_extraction_requires_confirmation_before_active_schedule_and_creates_audit(tmp_path: Path) -> None:
    transcript = "Raat ko khane ke baad Metformin 500 mg tablet leni hai."
    provider = StubLlmProvider(
        {
            "schema_version": "1.0",
            "language": "hi-IN",
            "medications": [
                {
                    "name": "Metformin",
                    "brand_name": None,
                    "generic_name": "Metformin",
                    "strength": "500 mg",
                    "formulation": "tablet",
                    "dose_instruction": "1 tablet",
                    "frequency": "once_daily",
                    "times": [],
                    "food_instruction": "after_food",
                    "duration_days": None,
                    "source_quotes": [transcript],
                    "confidence": 0.9,
                    "needs_review": True,
                    "missing_fields": ["times", "duration_days"],
                }
            ],
            "appointments": ["Follow up after 14 days"],
            "tests": ["HbA1c"],
            "lifestyle_instructions": ["Walk 20 minutes daily"],
            "global_warnings": [],
        }
    )
    client, repo = _setup_client(tmp_path, provider)
    headers = {"Authorization": "Bearer dev:owner-1"}

    patient_id = client.post("/api/v1/patients", headers=headers, json={"display_name": "Ramesh"}).json()["id"]
    consult_id = client.post(
        "/api/v1/consultations",
        headers=headers,
        json={"patient_id": patient_id, "language_hint": "hi-IN"},
    ).json()["id"]
    client.patch(
        f"/api/v1/consultations/{consult_id}/transcript",
        headers=headers,
        json={"transcript_text": transcript},
    )

    ext_resp = client.post(f"/api/v1/consultations/{consult_id}/extract", headers=headers)
    assert ext_resp.status_code == 200
    ext_body = ext_resp.json()
    assert ext_body["prescription_status"] == "NEEDS_REVIEW"
    assert ext_body["medications"][0]["needs_review"] is True
    assert "times" in ext_body["medications"][0]["missing_fields"]

    # Unconfirmed extraction must NOT create active schedules
    assert repo.list_active_schedules_for_patient(patient_id, "owner-1") == []

    transcript_route = f"/api/v1/consultations/{consult_id}/transcript"
    client.patch(transcript_route, headers=headers, json={"transcript_text": transcript + " Updated."}).raise_for_status()
    assert client.get(f"/api/v1/consultations/{consult_id}/extraction", headers=headers).status_code == 404
    replaced = client.post(f"/api/v1/consultations/{consult_id}/extract", headers=headers)
    replaced.raise_for_status()
    assert replaced.json()["prescription_id"] != ext_body["prescription_id"]
    ext_body = replaced.json()

    rx_id = ext_body["prescription_id"]
    med_id = ext_body["medications"][0]["id"]
    confirm_url = f"/api/v1/prescriptions/{rx_id}/confirm"
    reviewed = {
        "medication_id": med_id,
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
    for invalid in (
        {"dose_instruction": " "},
        {"end_date": None},
        {"end_date": "2026-11-29"},
        {"frequency": "as_needed"},
        {"frequency": "weekly"},
        {"frequency": "twice_daily"},
        {"frequency": "twice_daily", "local_times": ["20:30", "20:30"]},
        {"food_instruction": "unknown"},
    ):
        invalid_body = {"confirmed_by": "Ananya Sharma", "medications": [{**reviewed, **invalid}]}
        assert client.post(confirm_url, headers=headers, json=invalid_body).status_code == 422
    assert repo.list_active_schedules_for_patient(patient_id, "owner-1") == []

    body = {"confirmed_by": "Ananya Sharma", "medications": [reviewed]}
    confirm_resp = client.post(confirm_url, headers=headers, json=body)
    assert confirm_resp.status_code == 200
    assert confirm_resp.json()["status"] == "CONFIRMED"
    sched_id = confirm_resp.json()["schedules"][0]["id"]
    assert confirm_resp.json()["schedules"][0]["start_date"] == "2026-11-30"
    assert confirm_resp.json()["schedules"][0]["end_date"] == "2026-12-02"
    assert client.post(confirm_url, headers=headers, json=body).json() == confirm_resp.json()
    assert client.post(f"/api/v1/consultations/{consult_id}/extract", headers=headers).json()[
        "prescription_id"
    ] == rx_id

    active = repo.list_active_schedules_for_patient(patient_id, "owner-1")
    assert len(active) == 1
    assert active[0].local_times == ("20:30",)

    # Auditable edit increments version without erasing history
    edit_resp = client.patch(
        f"/api/v1/schedules/{sched_id}",
        headers=headers,
        json={"frequency": "once_daily", "local_times": ["21:00"], "food_instruction": "after_food"},
    )
    assert edit_resp.status_code == 200
    assert edit_resp.json()["schedule_version"] == 2
    assert edit_resp.json()["end_date"] == "2026-12-02"
    read_schedule = client.get(f"/api/v1/patients/{patient_id}/schedule", headers=headers)
    assert read_schedule.json()["schedules"][0]["start_date"] == "2026-11-30"
    assert read_schedule.json()["schedules"][0]["end_date"] == "2026-12-02"

    audits = repo.list_audit_events(patient_id, "owner-1")
    assert [a.action for a in audits] == ["prescription_confirmed", "schedule_edited"]


def test_no_medications_and_malformed_llm_output(tmp_path: Path) -> None:
    empty_provider = StubLlmProvider(
        {
            "schema_version": "1.0",
            "language": "en-IN",
            "medications": [],
            "appointments": [],
            "tests": [],
            "lifestyle_instructions": ["Drink plenty of water"],
            "global_warnings": [],
        }
    )
    client, _ = _setup_client(tmp_path / "empty", empty_provider)
    headers = {"Authorization": "Bearer dev:owner-1"}
    pid = client.post("/api/v1/patients", headers=headers, json={"display_name": "Ramesh"}).json()["id"]
    cid = client.post("/api/v1/consultations", headers=headers, json={"patient_id": pid}).json()["id"]
    client.patch(f"/api/v1/consultations/{cid}/transcript", headers=headers, json={"transcript_text": "Drink water."})
    res = client.post(f"/api/v1/consultations/{cid}/extract", headers=headers)
    assert res.status_code == 200
    assert res.json()["prescription_status"] == "DRAFT"

    bad_provider = StubLlmProvider(LlmProviderError("llm_malformed_json", "Bad JSON"))
    bad_client, _ = _setup_client(tmp_path / "bad", bad_provider)
    pid2 = bad_client.post("/api/v1/patients", headers=headers, json={"display_name": "Ramesh"}).json()["id"]
    cid2 = bad_client.post("/api/v1/consultations", headers=headers, json={"patient_id": pid2}).json()["id"]
    bad_client.patch(f"/api/v1/consultations/{cid2}/transcript", headers=headers, json={"transcript_text": "Take pill"})
    bad_res = bad_client.post(f"/api/v1/consultations/{cid2}/extract", headers=headers)
    assert bad_res.status_code == 422


@pytest.mark.anyio
async def test_openai_compatible_adapter_parses_response() -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": '{"schema_version":"1.0","language":"en-IN","medications":[],"appointments":[],"tests":[],"lifestyle_instructions":[],"global_warnings":[]}'
                        }
                    }
                ]
            },
        )

    adapter = OpenAICompatibleLlmAdapter(
        Settings(llm_provider="openai_compatible", llm_api_key="test-key"),
        transport=httpx.MockTransport(handler),
    )
    res = await adapter.extract(ExtractionInput(transcript_text="Rest today."))
    assert res.provider_name == "openai_compatible"
    assert res.raw_payload["schema_version"] == "1.0"


def test_clean_schema_for_gemini_strips_additional_properties() -> None:
    cleaned = clean_schema_for_gemini(ExtractionPayload.model_json_schema())
    assert "additionalProperties" not in str(cleaned)


@pytest.mark.parametrize(("upstream", "expected", "calls"), [
    (400, 502, 1), (403, 502, 1), (404, 502, 1), (429, 429, 1), (503, 503, 2), (504, 504, 1),
])
def test_gemini_rejections_return_safe_errors_without_schedules(
    tmp_path: Path, upstream: int, expected: int, calls: int,
) -> None:
    sdk = Mock(spec=genai.Client)
    error = errors.APIError(upstream, {"error": {"message": "private-upstream-detail"}})
    generate = AsyncMock(side_effect=error)
    sdk.aio.models.generate_content = generate
    client, repo = _setup_client(tmp_path, GeminiLlmAdapter(Settings(), client=sdk))
    headers = {"X-Dev-User-Id": "synthetic-owner"}
    pid = client.post("/api/v1/patients", headers=headers, json={"display_name": "Test"}).json()["id"]
    cid = client.post("/api/v1/consultations", headers=headers, json={"patient_id": pid}).json()["id"]
    path = f"/api/v1/consultations/{cid}"
    transcript = "Synthetic consultation for review."
    assert client.patch(path+"/transcript", headers=headers, json={"transcript_text": transcript}).is_success

    result = client.post(path+"/extract", headers=headers)
    assert result.status_code == expected
    assert result.json()["diagnostic_id"]
    assert "private-upstream-detail" not in result.text and transcript not in result.text
    assert generate.await_count == calls
    assert not repo.list_active_schedules_for_patient(pid, "synthetic-owner")


@pytest.mark.anyio
async def test_gemini_retries_busy_once_with_the_same_model_and_transcript() -> None:
    sdk = Mock(spec=genai.Client)
    generate = AsyncMock(side_effect=[
        errors.ServerError(503, {"error": {"status": "UNAVAILABLE"}}),
        Mock(text='{"schema_version":"1.0","language":"en-IN","medications":[]}'),
    ])
    sdk.aio.models.generate_content = generate
    adapter = GeminiLlmAdapter(Settings(), client=sdk)
    result = await adapter.extract(ExtractionInput("Synthetic consultation."))
    assert result.model_name == "gemini-3.5-flash-lite"
    assert result.raw_payload["medications"] == []
    first, retry = generate.await_args_list
    assert first == retry


@pytest.mark.anyio
async def test_gemini_retry_obeys_original_deadline() -> None:
    sdk = Mock(spec=genai.Client)
    sdk.aio.models.generate_content = AsyncMock(side_effect=errors.ServerError(503, {}))
    adapter = GeminiLlmAdapter(Settings(), client=sdk, timeout_seconds=0.02)
    with pytest.raises(LlmProviderError) as caught:
        await adapter.extract(ExtractionInput("Synthetic consultation."))
    assert caught.value.code == "llm_timeout"
    sdk.aio.models.generate_content.assert_awaited_once()
