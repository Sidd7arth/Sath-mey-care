"""Thin controller orchestrating consultation creation, audio upload, and STT."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

from fastapi import HTTPException, status

from caresaar_api.config.settings import Settings
from caresaar_api.middleware.auth import AuthenticatedActor
from caresaar_api.middleware.upload_validation import validate_uploaded_audio
from caresaar_api.repositories.consultation_repo import (
    BackendStateRepository,
    ConsultationRecord,
    PatientRecord,
)
from caresaar_api.schemas.consultations import (
    AudioUploadResponse,
    ConsultationResponse,
    PatientResponse,
    TranscriptHistoryResponse,
    TranscriptResponse,
)
from caresaar_api.schemas.contracts import ConsultationCreate, PatientCreate, TranscriptionStatus
from caresaar_api.services.storage.audio_storage import PrivateAudioStorage
from caresaar_api.services.transcription.transcription_service import TranscriptionService

logger = logging.getLogger("caresaar_api.consultations")


def _to_patient_response(record: PatientRecord) -> PatientResponse:
    return PatientResponse(
        id=record.id,  # type: ignore[arg-type]
        owner_user_id=record.owner_user_id,
        display_name=record.display_name,
        preferred_language=record.preferred_language,
        timezone=record.timezone,
        created_at=record.created_at,
    )


def _to_consultation_response(record: ConsultationRecord) -> ConsultationResponse:
    return ConsultationResponse(
        id=record.id,  # type: ignore[arg-type]
        patient_id=record.patient_id,  # type: ignore[arg-type]
        language_hint=record.language_hint,
        transcription_status=record.transcription_status,
        has_audio=bool(record.storage_key),
        audio_encoding=record.audio_encoding,
        audio_sample_rate_hz=record.audio_sample_rate_hz,
        audio_duration_seconds=record.audio_duration_seconds,
        retention_delete_at=record.retention_delete_at,
        created_at=record.created_at,
    )


def _to_transcript_response(record: ConsultationRecord) -> TranscriptResponse:
    return TranscriptResponse(
        consultation_id=record.id,  # type: ignore[arg-type]
        patient_id=record.patient_id,  # type: ignore[arg-type]
        transcription_status=record.transcription_status,
        transcript_text=record.transcript_text,
        original_transcript_text=record.original_transcript_text,
        detected_language=record.detected_language,
        edited_by_user=record.edited_by_user,
        error_code=record.error_code,
        error_message=record.error_message,
        updated_at=record.updated_at,
    )


class ConsultationController:
    """Coordinates repository authorization, private audio storage, and STT service."""

    def __init__(
        self,
        repo: BackendStateRepository,
        storage: PrivateAudioStorage,
        transcription_service: TranscriptionService,
        settings: Settings,
    ) -> None:
        self._repo = repo
        self._storage = storage
        self._transcription = transcription_service
        self._settings = settings

    def create_patient(
        self, body: PatientCreate, actor: AuthenticatedActor, *, only_if_missing: bool = False
    ) -> PatientResponse:
        rec: PatientRecord = self._repo.create_patient(
            owner_user_id=actor.user_id,
            display_name=body.display_name,
            preferred_language=body.preferred_language,
            timezone_name=body.timezone,
            only_if_missing=only_if_missing,
        )
        return _to_patient_response(rec)

    def get_primary_patient(self, actor: AuthenticatedActor) -> PatientResponse | None:
        record = self._repo.get_primary_patient(actor.user_id)
        return _to_patient_response(record) if record is not None else None

    def create_consultation(
        self,
        body: ConsultationCreate,
        actor: AuthenticatedActor,
    ) -> ConsultationResponse:
        rec = self._repo.create_consultation(
            patient_id=str(body.patient_id),
            actor_user_id=actor.user_id,
            language_hint=body.language_hint,
            recorded_at=body.recorded_at,
            request_id=body.request_id,
        )
        logger.info("Created consultation", extra={"consultation_id": rec.id})
        return _to_consultation_response(rec)

    def upload_audio(
        self,
        consultation_id: str,
        filename: str | None,
        content_type: str | None,
        payload: bytes,
        actor: AuthenticatedActor,
    ) -> AudioUploadResponse:
        existing = self._repo.get_consultation_for_actor(consultation_id, actor.user_id)
        if existing.transcription_status == TranscriptionStatus.SUCCEEDED:
            raise HTTPException(409, "This consultation already has a transcript.")
        meta = validate_uploaded_audio(filename, content_type, payload)
        ext = Path(meta.filename).suffix or ".wav"
        new_key, retention_at = self._storage.save_audio(consultation_id, ext, payload)
        try:
            updated = self._repo.attach_audio(
                consultation_id=consultation_id,
                actor_user_id=actor.user_id,
                storage_key=new_key,
                encoding=meta.encoding,
                sample_rate_hz=meta.sample_rate_hz,
                duration_seconds=meta.duration_seconds,
                retention_delete_at=retention_at,
                expected_storage_key=existing.storage_key,
            )
        except Exception:
            self._storage.delete_audio(new_key)
            raise
        if existing.storage_key:
            self._storage.delete_audio(existing.storage_key)
        logger.info(
            "Stored consultation audio",
            extra={"consultation_id": updated.id, "size_bytes": meta.size_bytes},
        )
        return AudioUploadResponse(
            consultation_id=updated.id,  # type: ignore[arg-type]
            has_audio=True,
            size_bytes=meta.size_bytes,
            encoding=meta.encoding,
            duration_seconds=meta.duration_seconds,
            retention_delete_at=retention_at,
        )

    async def transcribe(
        self,
        consultation_id: str,
        actor: AuthenticatedActor,
    ) -> TranscriptResponse:
        rec = self._repo.get_consultation_for_actor(consultation_id, actor.user_id)
        if rec.edited_by_user:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The transcript already contains user edits.",
            )
        if rec.transcription_status == TranscriptionStatus.SUCCEEDED:
            return _to_transcript_response(rec)
        if not rec.storage_key or not rec.audio_encoding:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Upload consultation audio before requesting transcription.",
            )
        if rec.retention_delete_at and rec.retention_delete_at <= datetime.now(UTC):
            raise HTTPException(
                410, "The recording expired. Upload a new recording to transcribe it."
            )
        try:
            audio_bytes = self._storage.read_audio(rec.storage_key)
        except FileNotFoundError:
            raise HTTPException(409, "The recording is no longer available.") from None
        hint = rec.language_hint
        primary = "hi-IN" if hint.startswith("hi") else "en-IN"
        codes = (primary,) + tuple(
            c for c in self._settings.google_stt_language_codes if c != primary
        )

        result = await self._transcription.transcribe_audio(
            audio_bytes=audio_bytes,
            encoding=rec.audio_encoding,
            sample_rate_hz=rec.audio_sample_rate_hz,
            language_codes=codes,
        )
        saved = self._repo.save_transcription_outcome(
            consultation_id=consultation_id,
            actor_user_id=actor.user_id,
            transcription_status=result.status,
            transcript_text=result.transcript_text,
            detected_language=result.detected_language,
            error_code=result.error_code,
            error_message=result.error_message,
            expected_storage_key=rec.storage_key,
        )
        logger.info(
            "Completed STT attempt",
            extra={
                "consultation_id": saved.id,
                "status": saved.transcription_status.value,
                "error_code": saved.error_code,
            },
        )
        if saved.transcription_status == TranscriptionStatus.UNAVAILABLE:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=result.error_message or "Speech-to-Text service is currently unavailable.",
            )
        if saved.transcription_status == TranscriptionStatus.FAILED:
            code = {
                "stt_timeout": status.HTTP_504_GATEWAY_TIMEOUT,
                "stt_invalid_response": status.HTTP_502_BAD_GATEWAY,
            }.get(saved.error_code or "", status.HTTP_422_UNPROCESSABLE_CONTENT)
            raise HTTPException(
                status_code=code,
                detail=result.error_message or "Transcription failed.",
            )
        return _to_transcript_response(saved)

    def get_transcript(
        self,
        consultation_id: str,
        actor: AuthenticatedActor,
    ) -> TranscriptResponse:
        rec = self._repo.get_consultation_for_actor(consultation_id, actor.user_id)
        return _to_transcript_response(rec)

    def list_transcripts(
        self, patient_id: str, actor: AuthenticatedActor, *, limit: int, offset: int
    ) -> TranscriptHistoryResponse:
        records = self._repo.list_transcripts_for_actor(
            patient_id, actor.user_id, limit=limit + 1, offset=offset
        )
        return TranscriptHistoryResponse(
            items=records[:limit], next_offset=offset + limit if len(records) > limit else None
        )

    def patch_transcript(
        self,
        consultation_id: str,
        transcript_text: str,
        actor: AuthenticatedActor,
    ) -> TranscriptResponse:
        saved = self._repo.update_corrected_transcript(
            consultation_id=consultation_id,
            actor_user_id=actor.user_id,
            transcript_text=transcript_text,
        )
        logger.info("Updated corrected transcript", extra={"consultation_id": saved.id})
        return _to_transcript_response(saved)
