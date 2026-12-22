"""Google Cloud Speech-to-Text provider adapter and protocol."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx
from google.auth.exceptions import GoogleAuthError
from pydantic import BaseModel, Field, ValidationError

from caresaar_api.config.settings import Settings
from caresaar_api.schemas.contracts import TranscriptionStatus
from caresaar_api.services.speech.google_auth import google_speech_auth_headers


@dataclass(frozen=True)
class TranscriptionInput:
    audio_bytes: bytes
    encoding: str
    sample_rate_hz: int | None
    language_codes: tuple[str, ...] = ("hi-IN", "en-IN")


@dataclass(frozen=True)
class TranscriptionResult:
    status: TranscriptionStatus
    transcript_text: str | None
    detected_language: str | None
    provider_name: str
    error_code: str | None = None
    error_message: str | None = None


class SpeechToTextProvider(Protocol):
    async def transcribe(self, data: TranscriptionInput) -> TranscriptionResult: ...


class SpeechAlternative(BaseModel):
    transcript: str = ""


class SpeechSegment(BaseModel):
    language_code: str | None = Field(default=None, alias="languageCode")
    alternatives: list[SpeechAlternative] = Field(default_factory=list)


class SpeechResponse(BaseModel):
    results: list[SpeechSegment] = Field(default_factory=list)


class GoogleSttAdapter:
    """Calls Google Cloud Speech-to-Text v1 synchronous recognize endpoint."""

    _RECOGNIZE_URL = "https://speech.googleapis.com/v1/speech:recognize"

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
        access_token_override: str | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._access_token_override = access_token_override
        self._timeout = timeout_seconds

    def is_configured(self) -> bool:
        if self._access_token_override:
            return True
        cred_path = self._settings.google_application_credentials
        return bool(
            self._settings.google_cloud_project_id
            and cred_path
            and Path(cred_path).is_file()
        )

    async def transcribe(self, data: TranscriptionInput) -> TranscriptionResult:
        if not self.is_configured():
            return TranscriptionResult(
                status=TranscriptionStatus.UNAVAILABLE,
                transcript_text=None,
                detected_language=None,
                provider_name="google_cloud_stt",
                error_code="stt_unconfigured",
                error_message="Google Cloud Speech-to-Text credentials are not configured.",
            )

        try:
            headers = await asyncio.to_thread(
                google_speech_auth_headers,
                self._settings.google_application_credentials,
                self._access_token_override,
            )
        except (GoogleAuthError, OSError, RuntimeError, ValueError):
            return TranscriptionResult(
                status=TranscriptionStatus.UNAVAILABLE,
                transcript_text=None,
                detected_language=None,
                provider_name="google_cloud_stt",
                error_code="stt_auth_error",
                error_message="Could not authenticate with Google Cloud Speech-to-Text.",
            )

        primary_lang = data.language_codes[0] if data.language_codes else "hi-IN"
        alt_langs = [code for code in data.language_codes[1:] if code != primary_lang]
        config: dict[str, Any] = {
            "encoding": data.encoding,
            "languageCode": primary_lang,
            "enableAutomaticPunctuation": True,
        }
        if data.sample_rate_hz:
            config["sampleRateHertz"] = data.sample_rate_hz
        if alt_langs:
            config["alternativeLanguageCodes"] = alt_langs[:3]

        body = {
            "config": config,
            "audio": {"content": base64.b64encode(data.audio_bytes).decode("ascii")},
        }

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    self._RECOGNIZE_URL,
                    headers=headers,
                    json=body,
                )
        except httpx.TimeoutException:
            return TranscriptionResult(
                status=TranscriptionStatus.FAILED,
                transcript_text=None,
                detected_language=None,
                provider_name="google_cloud_stt",
                error_code="stt_timeout",
                error_message="Transcription request timed out. Please retry.",
            )
        except httpx.RequestError:
            return TranscriptionResult(
                status=TranscriptionStatus.UNAVAILABLE,
                transcript_text=None,
                detected_language=None,
                provider_name="google_cloud_stt",
                error_code="stt_network_error",
                error_message="Unable to reach Google Cloud Speech-to-Text.",
            )

        if response.status_code == 429:
            return TranscriptionResult(
                status=TranscriptionStatus.UNAVAILABLE,
                transcript_text=None,
                detected_language=None,
                provider_name="google_cloud_stt",
                error_code="stt_quota_exceeded",
                error_message="Speech-to-Text quota limit reached. Please try again later.",
            )
        if response.status_code in (401, 403):
            return TranscriptionResult(
                status=TranscriptionStatus.UNAVAILABLE,
                transcript_text=None,
                detected_language=None,
                provider_name="google_cloud_stt",
                error_code="stt_access_denied",
                error_message="Google Cloud did not authorize speech transcription.",
            )
        if not response.is_success:
            return TranscriptionResult(
                status=TranscriptionStatus.FAILED,
                transcript_text=None,
                detected_language=None,
                provider_name="google_cloud_stt",
                error_code=f"stt_http_{response.status_code}",
                error_message="Speech-to-Text rejected the audio request.",
            )

        try:
            payload = SpeechResponse.model_validate_json(response.content)
        except ValidationError:
            return TranscriptionResult(
                status=TranscriptionStatus.FAILED,
                transcript_text=None,
                detected_language=None,
                provider_name="google_cloud_stt",
                error_code="stt_invalid_response",
                error_message="Speech-to-Text returned an invalid response. Please retry.",
            )
        segments: list[str] = []
        detected_lang: str | None = primary_lang
        for item in payload.results:
            if item.language_code:
                detected_lang = item.language_code
            if item.alternatives:
                text = item.alternatives[0].transcript.strip()
                if text:
                    segments.append(text)

        transcript = " ".join(segments).strip()
        if not transcript:
            return TranscriptionResult(
                status=TranscriptionStatus.FAILED,
                transcript_text="",
                detected_language=detected_lang,
                provider_name="google_cloud_stt",
                error_code="stt_empty_transcript",
                error_message="No speech could be transcribed from the audio.",
            )

        return TranscriptionResult(
            status=TranscriptionStatus.SUCCEEDED,
            transcript_text=transcript,
            detected_language=detected_lang,
            provider_name="google_cloud_stt",
        )
