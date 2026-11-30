"""Consultation, audio upload, and transcript API schemas."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from caresaar_api.schemas.contracts import LanguageCode, TranscriptionStatus


class PatientResponse(BaseModel):
    id: UUID
    owner_user_id: str
    display_name: str
    preferred_language: LanguageCode
    timezone: str
    created_at: datetime


class ConsultationResponse(BaseModel):
    id: UUID
    patient_id: UUID
    language_hint: str
    transcription_status: TranscriptionStatus
    has_audio: bool
    audio_encoding: str | None = None
    audio_sample_rate_hz: int | None = None
    audio_duration_seconds: float | None = None
    retention_delete_at: datetime | None = None
    created_at: datetime


class AudioUploadResponse(BaseModel):
    consultation_id: UUID
    has_audio: bool
    size_bytes: int
    encoding: str
    duration_seconds: float | None = None
    retention_delete_at: datetime


class TranscriptResponse(BaseModel):
    consultation_id: UUID
    patient_id: UUID
    transcription_status: TranscriptionStatus
    transcript_text: str | None = None
    original_transcript_text: str | None = None
    detected_language: str | None = None
    edited_by_user: bool = False
    error_code: str | None = None
    error_message: str | None = None
    updated_at: datetime


class TranscriptSummary(BaseModel):
    consultation_id: UUID
    recorded_at: datetime


class TranscriptHistoryResponse(BaseModel):
    items: list[TranscriptSummary]
    next_offset: int | None
