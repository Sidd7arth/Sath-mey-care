"""Google Cloud Text-to-Speech adapter and protocol."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Protocol

import httpx
from google.auth.exceptions import GoogleAuthError

from caresaar_api.config.settings import Settings
from caresaar_api.services.speech.google_auth import google_speech_auth_headers


@dataclass(frozen=True)
class TtsInput:
    text: str
    language_code: str = "hi-IN"
    audio_encoding: str = "MP3"


@dataclass(frozen=True)
class TtsAsset:
    available: bool
    audio_bytes: bytes | None
    audio_encoding: str
    language_code: str
    voice_name: str
    provider_name: str
    error_code: str | None = None
    error_message: str | None = None


class TextToSpeechProvider(Protocol):
    async def synthesize(self, data: TtsInput) -> TtsAsset: ...


class GoogleTtsAdapter:
    """Calls Google Cloud Text-to-Speech v1 synthesize endpoint."""

    _SYNTHESIZE_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"

    _DEFAULT_VOICES: ClassVar[dict[str, str]] = {
        "hi-IN": "hi-IN-Standard-A",
        "en-IN": "en-IN-Standard-A",
    }

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
        access_token_override: str | None = None,
        timeout_seconds: float = 20.0,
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

    async def synthesize(self, data: TtsInput) -> TtsAsset:
        lang = "hi-IN" if data.language_code.startswith("hi") else "en-IN"
        voice_name = self._DEFAULT_VOICES[lang]

        if not self.is_configured():
            return TtsAsset(
                available=False,
                audio_bytes=None,
                audio_encoding=data.audio_encoding,
                language_code=lang,
                voice_name=voice_name,
                provider_name="google_cloud_tts",
                error_code="tts_unconfigured",
                error_message="Google Cloud Text-to-Speech is not configured.",
            )

        try:
            headers = await asyncio.to_thread(
                google_speech_auth_headers,
                self._settings.google_application_credentials,
                self._access_token_override,
            )
        except (GoogleAuthError, OSError, RuntimeError, ValueError):
            return TtsAsset(
                available=False,
                audio_bytes=None,
                audio_encoding=data.audio_encoding,
                language_code=lang,
                voice_name=voice_name,
                provider_name="google_cloud_tts",
                error_code="tts_auth_error",
                error_message="Could not authenticate with Google Cloud Text-to-Speech.",
            )

        body = {
            "input": {"text": data.text},
            "voice": {"languageCode": lang, "name": voice_name},
            "audioConfig": {
                "audioEncoding": data.audio_encoding,
                "speakingRate": 0.92,
            },
        }
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    self._SYNTHESIZE_URL,
                    headers=headers,
                    json=body,
                )
        except httpx.TimeoutException:
            return TtsAsset(
                available=False,
                audio_bytes=None,
                audio_encoding=data.audio_encoding,
                language_code=lang,
                voice_name=voice_name,
                provider_name="google_cloud_tts",
                error_code="tts_timeout",
                error_message="Text-to-Speech synthesis timed out.",
            )
        except httpx.RequestError:
            return TtsAsset(
                available=False,
                audio_bytes=None,
                audio_encoding=data.audio_encoding,
                language_code=lang,
                voice_name=voice_name,
                provider_name="google_cloud_tts",
                error_code="tts_network_error",
                error_message="Could not reach Google Cloud Text-to-Speech.",
            )

        if response.status_code >= 400:
            return TtsAsset(
                available=False,
                audio_bytes=None,
                audio_encoding=data.audio_encoding,
                language_code=lang,
                voice_name=voice_name,
                provider_name="google_cloud_tts",
                error_code=f"tts_http_{response.status_code}",
                error_message="Text-to-Speech synthesis request was rejected.",
            )

        audio_b64 = response.json().get("audioContent", "")
        if not audio_b64:
            return TtsAsset(
                available=False,
                audio_bytes=None,
                audio_encoding=data.audio_encoding,
                language_code=lang,
                voice_name=voice_name,
                provider_name="google_cloud_tts",
                error_code="tts_empty_audio",
                error_message="Text-to-Speech returned empty audio.",
            )

        return TtsAsset(
            available=True,
            audio_bytes=base64.b64decode(audio_b64),
            audio_encoding=data.audio_encoding,
            language_code=lang,
            voice_name=voice_name,
            provider_name="google_cloud_tts",
        )
