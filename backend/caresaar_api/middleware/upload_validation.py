"""Audio upload validation enforcing MIME type, size, and Google STT sync duration limits."""

from __future__ import annotations

import io
import wave
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException, Request, status
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

MAX_SYNC_AUDIO_BYTES = 10 * 1024 * 1024  # 10 MB Google Cloud STT synchronous limit
MAX_SYNC_DURATION_SECONDS = 60.0
MAX_MULTIPART_BYTES = MAX_SYNC_AUDIO_BYTES + 64 * 1024


class UploadTooLarge(MultiPartException):
    """Stop parsing and close any multipart temporary files."""


async def _bounded_upload_body(request: Request) -> AsyncGenerator[bytes, None]:
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_MULTIPART_BYTES:
            raise UploadTooLarge("Audio request exceeds the upload limit.")
        yield chunk


async def read_audio_form(request: Request) -> tuple[str | None, str | None, bytes]:
    """Read one multipart file with a limit on the full request, including framing."""
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "multipart/form-data":
        raise HTTPException(415, "Upload audio as a multipart form with a file field.")
    try:
        parser = MultiPartParser(
            request.headers, _bounded_upload_body(request), max_files=1, max_fields=0
        )
        form = await parser.parse()
    except UploadTooLarge as exc:
        raise HTTPException(413, exc.message) from exc
    except MultiPartException as exc:
        raise HTTPException(400, "Invalid multipart audio upload.") from exc
    try:
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise HTTPException(422, "The multipart file field is required.")
        return file.filename, file.content_type, await file.read(MAX_SYNC_AUDIO_BYTES + 1)
    finally:
        await form.close()


ALLOWED_AUDIO_CONTENT_TYPES: dict[str, str] = {
    "audio/wav": "LINEAR16",
    "audio/x-wav": "LINEAR16",
    "audio/wave": "LINEAR16",
    "audio/vnd.wave": "LINEAR16",
    "audio/flac": "FLAC",
    "audio/x-flac": "FLAC",
    "audio/mpeg": "MP3",
    "audio/mp3": "MP3",
    "audio/ogg": "OGG_OPUS",
    "audio/webm": "WEBM_OPUS",
}

ALLOWED_EXTENSIONS: dict[str, str] = {
    ".wav": "LINEAR16",
    ".flac": "FLAC",
    ".mp3": "MP3",
    ".ogg": "OGG_OPUS",
    ".webm": "WEBM_OPUS",
}


@dataclass(frozen=True)
class ValidatedAudioMetadata:
    filename: str
    content_type: str
    encoding: str
    size_bytes: int
    sample_rate_hz: int | None
    duration_seconds: float | None


def validate_uploaded_audio(
    filename: str | None,
    content_type: str | None,
    payload: bytes,
) -> ValidatedAudioMetadata:
    """Validate audio size, MIME/extension, and WAV header metadata for sync STT."""
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded audio file is empty.",
        )

    if len(payload) > MAX_SYNC_AUDIO_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Audio exceeds the 10 MB synchronous transcription limit.",
        )

    normalized_mime = (content_type or "").split(";")[0].strip().lower()
    ext = Path(filename or "").suffix.lower()

    encoding = ALLOWED_AUDIO_CONTENT_TYPES.get(normalized_mime)
    extension_encoding = ALLOWED_EXTENSIONS.get(ext)
    if normalized_mime in ("", "application/octet-stream"):
        encoding = extension_encoding
    if encoding is None or (ext and extension_encoding != encoding):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Unsupported audio format. Accepted formats: WAV, FLAC, MP3, OGG, WEBM.",
        )

    sample_rate_hz: int | None = None
    duration_seconds: float | None = None

    if encoding == "LINEAR16":
        try:
            with wave.open(io.BytesIO(payload), "rb") as wf:
                channels = wf.getnchannels()
                sample_width = wf.getsampwidth()
                sample_rate_hz = wf.getframerate()
                frames = wf.getnframes()
                if frames * channels * sample_width > len(payload):
                    raise wave.Error("Truncated audio")
                if len(wf.readframes(frames)) != frames * channels * sample_width:
                    raise wave.Error("Truncated audio")
        except (wave.Error, EOFError) as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Malformed WAV audio header.",
            ) from exc

        if channels not in (1, 2) or sample_width != 2 or sample_rate_hz < 8000:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="WAV audio must be 16-bit PCM with sample rate >= 8000 Hz.",
            )

        duration_seconds = frames / float(sample_rate_hz)
        if duration_seconds <= 0.0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="WAV audio contains zero frames.",
            )
        if duration_seconds > MAX_SYNC_DURATION_SECONDS:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Audio exceeds the 60-second synchronous transcription limit.",
            )

    return ValidatedAudioMetadata(
        filename=Path(filename or "recording.wav").name,
        content_type=normalized_mime or "application/octet-stream",
        encoding=encoding,
        size_bytes=len(payload),
        sample_rate_hz=sample_rate_hz,
        duration_seconds=duration_seconds,
    )
