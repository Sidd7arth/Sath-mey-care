"""Typed HTTP client for the Caresaar backend API. Never holds provider credentials."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from pydantic import BaseModel, Field, ValidationError

from caresaar.core.error.errors import ClientError, ErrorKind


class BackendHealth(BaseModel):
    status: str
    service: str
    version: str
    environment: str
    auth_mode: str
    timestamp_utc: datetime
    integrations: dict[str, str]


class RemotePatient(BaseModel):
    id: str
    owner_user_id: str
    display_name: str
    preferred_language: str
    timezone: str
    created_at: datetime


class RemoteSession(BaseModel):
    user_id: UUID
    access_token: str = Field(min_length=1, repr=False)
    refresh_token: str | None = Field(default=None, min_length=1, repr=False)


class RemoteConsultation(BaseModel):
    id: str
    patient_id: str
    language_hint: str
    transcription_status: str
    has_audio: bool
    audio_encoding: str | None = None
    audio_sample_rate_hz: int | None = None
    audio_duration_seconds: float | None = None
    retention_delete_at: datetime | None = None
    created_at: datetime


class AudioUploadResult(BaseModel):
    consultation_id: str
    has_audio: bool
    size_bytes: int
    encoding: str
    duration_seconds: float | None = None
    retention_delete_at: datetime


class RemoteTranscript(BaseModel):
    consultation_id: str
    patient_id: str
    transcription_status: str
    transcript_text: str | None = None
    original_transcript_text: str | None = None
    detected_language: str | None = None
    edited_by_user: bool = False
    error_code: str | None = None
    error_message: str | None = None
    updated_at: datetime


class RemoteTranscriptSummary(BaseModel):
    consultation_id: str
    recorded_at: datetime


class RemoteTranscriptHistory(BaseModel):
    items: list[RemoteTranscriptSummary]
    next_offset: int | None


class RemoteExtractedMedication(BaseModel):
    id: str
    name: str
    brand_name: str | None = None
    generic_name: str | None = None
    strength: str | None = None
    formulation: str | None = None
    dose_instruction: str | None = None
    frequency: str | None = None
    times: list[str]
    food_instruction: str | None = None
    duration_days: int | None = None
    source_quotes: list[str]
    confidence: float | None = None
    needs_review: bool
    missing_fields: list[str]
    review_status: str


class RemoteExtractionPayload(BaseModel):
    schema_version: str
    language: str
    medications: list[dict[str, Any]]
    appointments: list[str]
    tests: list[str]
    lifestyle_instructions: list[str]
    global_warnings: list[str]


class RemoteExtractionResponse(BaseModel):
    consultation_id: str
    prescription_id: str
    patient_id: str
    prescription_status: str
    provider_name: str
    model_name: str
    schema_version: str
    payload: RemoteExtractionPayload
    medications: list[RemoteExtractedMedication]
    updated_at: datetime


class RemoteConfirmedSchedule(BaseModel):
    id: str
    medication_id: str
    name: str
    strength: str | None = None
    formulation: str | None = None
    dose_instruction: str | None = None
    frequency: str
    local_times: list[str]
    food_instruction: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    timezone: str
    is_active: bool
    schedule_version: int
    confirmed_at: datetime


class RemotePrescriptionConfirmResponse(BaseModel):
    prescription_id: str
    patient_id: str
    status: str
    confirmed_by: str
    confirmed_at: datetime
    schedules: list[RemoteConfirmedSchedule]


class RemoteMedicationSearchCandidate(BaseModel):
    name: str
    brand_name: str | None = None
    generic_name: str | None = None
    strength: str | None = None
    formulation: str | None = None
    source_id: str
    source: str
    source_url: str | None = None
    retrieved_at_utc: datetime
    raw_payload_hash: str
    image_url: str | None = None
    match_status: str


class RemoteMedicationSearchResponse(BaseModel):
    provider_status: str
    is_demo: bool
    warnings: list[str]
    candidates: list[RemoteMedicationSearchCandidate]


class RemoteScheduleTts(BaseModel):
    local_time: str | None = None
    schedule_id: str
    schedule_version: int
    phrase_hash: str
    announcement_text: str
    language_code: str
    voice_name: str
    audio_encoding: str
    audio_base64: str | None = None
    available: bool
    error_code: str | None = None
    error_message: str | None = None


class RemoteCaregiver(BaseModel):
    id: str
    patient_id: str
    display_name: str
    phone_e164: str
    is_primary: bool
    whatsapp_opt_in_at: datetime | None = None
    created_at: datetime


class RemoteDemoBinding(BaseModel):
    patient_id: UUID
    schedule_id: UUID
    event_id: UUID


class RemoteNotificationAttempt(BaseModel):
    mocked: bool = False
    id: str
    reminder_event_id: str
    channel: str
    provider_message_id: str | None = None
    request_status: str
    delivery_status: str | None = None
    attempted_at: datetime
    error_code: str | None = None


class CaresaarApiClient:
    """Thin typed HTTP adapter talking exclusively to the Caresaar backend."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8000",
        bearer_token: str | None = None,
        timeout_seconds: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._bearer_token = bearer_token
        self._timeout = timeout_seconds
        self._transport = transport

    def set_bearer_token(self, token: str | None) -> None:
        self._bearer_token = token

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._bearer_token:
            headers["Authorization"] = f"Bearer {self._bearer_token}"
        return headers

    def _client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self.base_url,
            timeout=self._timeout,
            headers=self._headers(),
            transport=self._transport,
        )

    def _raise_for_response(self, response: httpx.Response) -> None:
        if response.status_code < 400:
            return
        diagnostic_id: str | None = None
        message = f"Backend returned status {response.status_code}."
        try:
            payload: dict[str, Any] = response.json()
            if isinstance(payload, dict):
                if isinstance(payload.get("message"), str):
                    message = payload["message"]
                if isinstance(payload.get("diagnostic_id"), str):
                    diagnostic_id = payload["diagnostic_id"]
        except ValueError:
            pass

        if response.status_code in (401, 403):
            kind = ErrorKind.UNAUTHORIZED
        elif response.status_code == 503:
            kind = ErrorKind.UNAVAILABLE
        elif response.status_code in (400, 413, 415, 422):
            kind = ErrorKind.VALIDATION
        else:
            kind = ErrorKind.SERVER_ERROR
        raise ClientError(kind=kind, message=message, diagnostic_id=diagnostic_id)

    def _request(
        self, method: str, url: str, *, allow_not_found: bool = False, **kwargs: Any
    ) -> httpx.Response:
        try:
            with self._client() as client:
                response = client.request(method, url, **kwargs)
        except httpx.RequestError as exc:
            raise ClientError(
                kind=ErrorKind.NETWORK_UNAVAILABLE,
                message="Could not reach the Caresaar backend. Offline reminders continue locally.",
            ) from exc
        if not (allow_not_found and response.status_code == 404):
            self._raise_for_response(response)
        return response

    def health_check(self) -> BackendHealth:
        """Query GET /health to verify backend reachability and readiness."""
        response = self._request("GET", "/health")
        return BackendHealth.model_validate(response.json())

    def sign_in(self, email: str, password: str) -> RemoteSession:
        response = self._request(
            "POST", "/api/v1/auth/sign-in", json={"email": email, "password": password}
        )
        try:
            return RemoteSession.model_validate_json(response.content)
        except ValidationError:
            raise ClientError(ErrorKind.SERVER_ERROR, "The sign-in response was invalid.") from None

    def sign_up(self, email: str, password: str) -> RemoteSession | None:
        response = self._request(
            "POST", "/api/v1/auth/sign-up", json={"email": email, "password": password}
        )
        try:
            payload = response.json()
            return RemoteSession.model_validate(payload) if payload is not None else None
        except ValueError:
            raise ClientError(ErrorKind.SERVER_ERROR, "The sign-up response was invalid.") from None

    def refresh_session(self, refresh_token: str) -> RemoteSession:
        response = self._request("POST", "/api/v1/auth/refresh", json={"refresh_token": refresh_token})
        try:
            session = RemoteSession.model_validate_json(response.content)
        except ValidationError:
            raise ClientError(ErrorKind.SERVER_ERROR, "The sign-in response was invalid.") from None
        if not session.refresh_token:
            raise ClientError(ErrorKind.SERVER_ERROR, "The sign-in response was incomplete.")
        return session

    def get_primary_patient(self) -> RemotePatient | None:
        response = self._request("GET", "/api/v1/patients/me")
        try:
            payload = response.json()
            return RemotePatient.model_validate(payload) if payload is not None else None
        except ValueError:
            raise ClientError(ErrorKind.SERVER_ERROR, "The profile could not be loaded.") from None

    def set_up_primary_patient(
        self, display_name: str, preferred_language: str, timezone_name: str
    ) -> RemotePatient:
        response = self._request(
            "POST", "/api/v1/patients/me",
            json={
                "display_name": display_name,
                "preferred_language": preferred_language,
                "timezone": timezone_name,
            },
        )
        try:
            return RemotePatient.model_validate_json(response.content)
        except ValidationError:
            raise ClientError(ErrorKind.SERVER_ERROR, "The profile response was invalid.") from None

    def create_patient(
        self,
        display_name: str,
        preferred_language: str = "en",
        timezone_name: str = "Asia/Kolkata",
    ) -> RemotePatient:
        response = self._request(
            "POST",
            "/api/v1/patients",
            json={
                "display_name": display_name,
                "preferred_language": preferred_language,
                "timezone": timezone_name,
            },
        )
        return RemotePatient.model_validate(response.json())

    def create_consultation(
        self,
        patient_id: str,
        language_hint: str = "hi-IN",
        *, request_id: UUID | None = None,
    ) -> RemoteConsultation:
        payload = {"patient_id": patient_id, "language_hint": language_hint}
        if request_id is not None:
            payload["request_id"] = str(request_id)
        response = self._request(
            "POST",
            "/api/v1/consultations",
            json=payload,
        )
        return RemoteConsultation.model_validate(response.json())

    def upload_consultation_audio(
        self,
        consultation_id: str,
        audio_path: Path,
        mime_type: str = "audio/wav",
    ) -> AudioUploadResult:
        with audio_path.open("rb") as fh:
            response = self._request(
                "POST",
                f"/api/v1/consultations/{consultation_id}/audio",
                files={"file": (audio_path.name, fh, mime_type)},
            )
        return AudioUploadResult.model_validate(response.json())

    def transcribe_consultation(self, consultation_id: str) -> RemoteTranscript:
        response = self._request("POST", f"/api/v1/consultations/{consultation_id}/transcribe")
        return RemoteTranscript.model_validate(response.json())

    def get_transcript(self, consultation_id: str) -> RemoteTranscript:
        response = self._request("GET", f"/api/v1/consultations/{consultation_id}/transcript")
        try:
            return RemoteTranscript.model_validate_json(response.content)
        except ValidationError:
            raise ClientError(ErrorKind.SERVER_ERROR, "The transcript could not be loaded.") from None

    def list_transcripts(self, patient_id: str, offset: int = 0) -> RemoteTranscriptHistory:
        response = self._request(
            "GET", f"/api/v1/patients/{patient_id}/transcripts", params={"offset": offset}
        )
        try:
            return RemoteTranscriptHistory.model_validate_json(response.content)
        except ValidationError:
            raise ClientError(ErrorKind.SERVER_ERROR, "The transcripts could not be loaded.") from None

    def update_transcript(self, consultation_id: str, transcript_text: str) -> RemoteTranscript:
        response = self._request(
            "PATCH",
            f"/api/v1/consultations/{consultation_id}/transcript",
            json={"transcript_text": transcript_text},
        )
        return RemoteTranscript.model_validate(response.json())

    def extract_consultation(self, consultation_id: str) -> RemoteExtractionResponse:
        response = self._request(
            "POST", f"/api/v1/consultations/{consultation_id}/extract",
            timeout=max(self._timeout, 40.0),
        )
        return RemoteExtractionResponse.model_validate_json(response.content)

    def get_extraction(self, consultation_id: str) -> RemoteExtractionResponse:
        response = self._request("GET", f"/api/v1/consultations/{consultation_id}/extraction")
        return RemoteExtractionResponse.model_validate_json(response.content)

    def confirm_prescription(
        self,
        prescription_id: str,
        confirmed_by: str,
        medications: list[dict[str, Any]],
    ) -> RemotePrescriptionConfirmResponse:
        response = self._request(
            "POST",
            f"/api/v1/prescriptions/{prescription_id}/confirm",
            json={"confirmed_by": confirmed_by, "medications": medications},
        )
        return RemotePrescriptionConfirmResponse.model_validate_json(response.content)

    def search_medications(
        self,
        name: str,
        strength: str | None = None,
        formulation: str | None = None,
    ) -> RemoteMedicationSearchResponse:
        response = self._request(
            "POST",
            "/api/v1/medications/search",
            json={"name": name, "strength": strength, "formulation": formulation},
            timeout=max(self._timeout, 20.0),
        )
        return RemoteMedicationSearchResponse.model_validate_json(response.content)

    def get_patient_schedule(self, patient_id: str) -> list[RemoteConfirmedSchedule]:
        response = self._request("GET", f"/api/v1/patients/{patient_id}/schedule")
        raw = response.json()
        return [RemoteConfirmedSchedule.model_validate(s) for s in raw.get("schedules", [])]

    def sync_reminder_events(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        response = self._request(
            "POST",
            "/api/v1/reminder-events",
            json={"events": events},
        )
        return dict(response.json())

    def synthesize_schedule_tts(
        self,
        schedule_id: str,
        local_time: str,
        language: str = "hi-IN",
    ) -> RemoteScheduleTts:
        response = self._request(
            "POST",
            f"/api/v1/schedules/{schedule_id}/tts",
            json={"local_time": local_time, "language": language},
        )
        return RemoteScheduleTts.model_validate(response.json())

    def bind_demo_approval(self, occurrence_id: str, scheduled_at: datetime,
                           approved_at: datetime) -> RemoteDemoBinding:
        response = self._request("POST", "/api/v1/development/reminder-demo/approval", json={
            "occurrence_id": occurrence_id, "scheduled_at": scheduled_at.isoformat(),
            "approved_at": approved_at.isoformat(),
        })
        return RemoteDemoBinding.model_validate(response.json())

    def register_caregiver(
        self,
        patient_id: str,
        display_name: str,
        phone_e164: str,
        is_primary: bool = True,
        whatsapp_opt_in_at: datetime | None = None,
    ) -> RemoteCaregiver:
        response = self._request(
            "POST",
            "/api/v1/caregivers",
            json={
                "patient_id": patient_id,
                "display_name": display_name,
                "phone_e164": phone_e164,
                "is_primary": is_primary,
                "whatsapp_opt_in_at": whatsapp_opt_in_at.isoformat() if whatsapp_opt_in_at else None,
            },
        )
        return self._parse_primary_caregiver(response, patient_id, is_primary)

    def get_primary_caregiver(self, patient_id: str) -> RemoteCaregiver | None:
        response = self._request(
            "GET", f"/api/v1/patients/{patient_id}/caregiver", allow_not_found=True
        )
        if response.status_code == 404:
            return None
        return self._parse_primary_caregiver(response, patient_id, True)

    @staticmethod
    def _parse_primary_caregiver(
        response: httpx.Response, patient_id: str, is_primary: bool
    ) -> RemoteCaregiver:
        try:
            contact = RemoteCaregiver.model_validate_json(response.content)
            if contact.patient_id == patient_id and contact.is_primary == is_primary:
                return contact
        except ValidationError:
            pass
        raise ClientError(ErrorKind.SERVER_ERROR, "The caregiver response was invalid.")

    def list_notifications(self, patient_id: str) -> list[RemoteNotificationAttempt]:
        response = self._request("GET", f"/api/v1/patients/{patient_id}/notifications")
        return [RemoteNotificationAttempt.model_validate(item) for item in response.json()]
