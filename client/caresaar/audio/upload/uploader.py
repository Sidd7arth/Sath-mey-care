"""Audio validation and idempotent consultation upload/transcription coordinator."""

from __future__ import annotations

import wave
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from uuid import uuid4

from caresaar.core.error.errors import ClientError, ErrorKind
from caresaar.core.network.api_client import (
    AudioUploadResult,
    CaresaarApiClient,
    RemoteTranscript,
)

MAX_SYNC_AUDIO_BYTES = 10 * 1024 * 1024
MAX_SYNC_DURATION_SECONDS = 60.0
ALLOWED_EXTENSIONS: dict[str, str] = {
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".webm": "audio/webm",
}


class UploadStatus(str, Enum):
    IDLE = "IDLE"
    UPLOADING = "UPLOADING"
    UPLOADED = "UPLOADED"
    FAILED = "FAILED"


@dataclass(frozen=True)
class LocalAudioValidation:
    path: Path
    mime_type: str
    size_bytes: int
    duration_seconds: float | None


def validate_local_audio(audio_path: Path) -> LocalAudioValidation:
    """Validate audio file format, size, and WAV duration before uploading."""
    if not audio_path.is_file():
        raise ClientError(kind=ErrorKind.VALIDATION, message="Audio file does not exist.")

    ext = audio_path.suffix.lower()
    mime = ALLOWED_EXTENSIONS.get(ext)
    if mime is None:
        raise ClientError(
            kind=ErrorKind.VALIDATION,
            message="Unsupported recording format. Expected WAV, FLAC, MP3, OGG, or WEBM.",
        )

    size_bytes = audio_path.stat().st_size
    if size_bytes == 0:
        raise ClientError(kind=ErrorKind.VALIDATION, message="Audio file is empty.")
    if size_bytes > MAX_SYNC_AUDIO_BYTES:
        raise ClientError(
            kind=ErrorKind.VALIDATION,
            message="Recording exceeds the 10 MB upload limit.",
        )

    duration: float | None = None
    if ext == ".wav":
        try:
            with wave.open(str(audio_path), "rb") as wf:
                rate = wf.getframerate()
                frames = wf.getnframes()
        except (EOFError, wave.Error) as exc:
            raise ClientError(kind=ErrorKind.VALIDATION, message="Invalid WAV file.") from exc
        if rate <= 0 or frames <= 0:
            raise ClientError(kind=ErrorKind.VALIDATION, message="WAV file has no audio frames.")
        duration = frames / float(rate)
        if duration > MAX_SYNC_DURATION_SECONDS:
            raise ClientError(
                kind=ErrorKind.VALIDATION,
                message="Recording exceeds the 60-second synchronous limit.",
            )

    return LocalAudioValidation(
        path=audio_path,
        mime_type=mime,
        size_bytes=size_bytes,
        duration_seconds=duration,
    )


class ConsultationUploadCoordinator:
    """Coordinates consultation creation, audio upload, and retry without duplicate IDs."""

    def __init__(self, api: CaresaarApiClient) -> None:
        self._api = api
        self.status: UploadStatus = UploadStatus.IDLE
        self.consultation_id: str | None = None
        self.last_error: str | None = None
        self._request_id = uuid4()
        self._uploaded: AudioUploadResult | None = None

    def reset(self) -> None:
        self.status = UploadStatus.IDLE
        self.consultation_id = None
        self.last_error = None
        self._request_id = uuid4()
        self._uploaded = None

    def upload_and_transcribe(
        self,
        patient_id: str,
        audio_path: Path,
        language_hint: str = "hi-IN",
    ) -> tuple[AudioUploadResult, RemoteTranscript]:
        validated = validate_local_audio(audio_path)
        self.status = UploadStatus.UPLOADING
        self.last_error = None
        try:
            if self.consultation_id is None:
                created = self._api.create_consultation(
                    patient_id=patient_id,
                    language_hint=language_hint,
                    request_id=self._request_id,
                )
                self.consultation_id = created.id

            if self._uploaded is None:
                self._uploaded = self._api.upload_consultation_audio(
                    consultation_id=self.consultation_id,
                    audio_path=validated.path,
                    mime_type=validated.mime_type,
                )
            self.status = UploadStatus.UPLOADED
            transcript = self._api.transcribe_consultation(self.consultation_id)
            return self._uploaded, transcript
        except ClientError as exc:
            if self.status != UploadStatus.UPLOADED:
                self.status = UploadStatus.FAILED
            self.last_error = exc.message
            raise
