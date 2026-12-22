"""Controller orchestrating LLM extraction and auditable human prescription confirmation."""

from __future__ import annotations

import logging
from uuid import UUID

from fastapi import HTTPException, status

from caresaar_api.middleware.auth import AuthenticatedActor
from caresaar_api.repositories.consultation_repo import (
    BackendStateRepository,
    ConfirmedScheduleRecord,
    PrescriptionExtractionRecord,
)
from caresaar_api.schemas.contracts import (
    ConfirmedFoodInstruction,
    FixedDailyTiming,
    PrescriptionConfirmRequest,
    ReviewStatus,
)
from caresaar_api.schemas.prescriptions import (
    ActiveScheduleSummary,
    ExtractedMedicationCandidateResponse,
    ExtractionResponse,
    PrescriptionConfirmResponse,
)
from caresaar_api.services.extraction.extraction_service import ExtractionService
from caresaar_api.services.extraction.llm_adapter import LlmProviderError

logger = logging.getLogger("caresaar_api.prescriptions")


class ScheduleEditRequest(FixedDailyTiming):
    food_instruction: ConfirmedFoodInstruction | None = None


def _to_extraction_response(rec: PrescriptionExtractionRecord) -> ExtractionResponse:
    candidates: list[ExtractedMedicationCandidateResponse] = []
    for idx, med in enumerate(rec.payload.medications):
        med_id = UUID(rec.medication_ids[idx]) if idx < len(rec.medication_ids) else UUID(int=0)
        candidates.append(
            ExtractedMedicationCandidateResponse(
                id=med_id,
                name=med.name,
                brand_name=med.brand_name,
                generic_name=med.generic_name,
                strength=med.strength,
                formulation=med.formulation,
                dose_instruction=med.dose_instruction,
                frequency=med.frequency,
                times=med.times,
                food_instruction=med.food_instruction,
                duration_days=med.duration_days,
                source_quotes=med.source_quotes,
                confidence=med.confidence,
                needs_review=med.needs_review,
                missing_fields=med.missing_fields,
                review_status=ReviewStatus.NEEDS_REVIEW,
            )
        )
    return ExtractionResponse(
        consultation_id=UUID(rec.consultation_id),
        prescription_id=UUID(rec.prescription_id),
        patient_id=UUID(rec.patient_id),
        prescription_status=rec.status,
        provider_name=rec.provider_name,
        model_name=rec.model_name,
        schema_version=rec.schema_version,
        payload=rec.payload,
        medications=candidates,
        updated_at=rec.updated_at,
    )


def to_schedule_summary(rec: ConfirmedScheduleRecord) -> ActiveScheduleSummary:
    return ActiveScheduleSummary(
        id=UUID(rec.id),
        medication_id=UUID(rec.medication_id),
        name=rec.name,
        strength=rec.strength,
        formulation=rec.formulation,
        dose_instruction=rec.dose_instruction,
        frequency=rec.frequency,
        local_times=list(rec.local_times),
        food_instruction=rec.food_instruction,
        start_date=rec.start_date,
        end_date=rec.end_date,
        timezone=rec.timezone,
        is_active=rec.is_active,
        schedule_version=rec.schedule_version,
        confirmed_at=rec.confirmed_at,
    )


class PrescriptionController:
    """Coordinates LLM candidate extraction and mandatory human confirmation."""

    def __init__(
        self,
        repo: BackendStateRepository,
        extraction_service: ExtractionService,
    ) -> None:
        self._repo = repo
        self._extraction = extraction_service

    async def extract_consultation(
        self,
        consultation_id: str,
        actor: AuthenticatedActor,
    ) -> ExtractionResponse:
        consult = self._repo.get_consultation_for_actor(consultation_id, actor.user_id)
        try:
            existing = self._repo.get_extraction_for_consultation(consultation_id, actor.user_id)
        except HTTPException as exc:
            if exc.status_code != status.HTTP_404_NOT_FOUND:
                raise
        else:
            if existing.status == "CONFIRMED":
                return _to_extraction_response(existing)
        if not consult.transcript_text or not consult.transcript_text.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Transcript text is required before extraction.",
            )

        try:
            outcome = await self._extraction.extract_instructions(
                transcript_text=consult.transcript_text,
                language_hint=consult.detected_language or consult.language_hint,
            )
        except LlmProviderError as exc:
            logger.warning("Medicine extraction failed", extra={
                "reason": exc.code,
                "upstream_status": exc.upstream_status,
                "exception_type": type(exc.__cause__).__name__ if exc.__cause__ else None,
            })
            http_status = {
                "llm_unconfigured": status.HTTP_503_SERVICE_UNAVAILABLE,
                "llm_network_error": status.HTTP_502_BAD_GATEWAY,
                "llm_provider_error": status.HTTP_502_BAD_GATEWAY,
                "llm_access_denied": status.HTTP_502_BAD_GATEWAY,
                "llm_model_unavailable": status.HTTP_502_BAD_GATEWAY,
                "llm_rate_limited": status.HTTP_429_TOO_MANY_REQUESTS,
                "llm_upstream_unavailable": status.HTTP_503_SERVICE_UNAVAILABLE,
                "llm_timeout": status.HTTP_504_GATEWAY_TIMEOUT,
            }.get(exc.code, status.HTTP_422_UNPROCESSABLE_CONTENT)
            raise HTTPException(status_code=http_status, detail=exc.message) from exc

        saved = self._repo.save_extraction_candidates(
            consultation_id=consultation_id,
            actor_user_id=actor.user_id,
            source_transcript=consult.transcript_text,
            provider_name=outcome.provider_name,
            model_name=outcome.model_name,
            payload=outcome.payload,
        )
        logger.info(
            "Saved candidate extraction",
            extra={
                "consultation_id": consultation_id,
                "prescription_id": saved.prescription_id,
                "medication_count": len(saved.payload.medications),
            },
        )
        return _to_extraction_response(saved)

    def get_extraction(
        self,
        consultation_id: str,
        actor: AuthenticatedActor,
    ) -> ExtractionResponse:
        saved = self._repo.get_extraction_for_consultation(consultation_id, actor.user_id)
        return _to_extraction_response(saved)

    def confirm_prescription(
        self,
        prescription_id: str,
        body: PrescriptionConfirmRequest,
        actor: AuthenticatedActor,
    ) -> PrescriptionConfirmResponse:
        rx_status, confirmed_at, schedules = self._repo.confirm_prescription(
            prescription_id=prescription_id,
            actor_user_id=actor.user_id,
            body=body,
        )
        patient_id = schedules[0].patient_id
        logger.info(
            "Confirmed prescription",
            extra={
                "prescription_id": prescription_id,
                "patient_id": patient_id,
                "schedule_count": len(schedules),
            },
        )
        return PrescriptionConfirmResponse(
            prescription_id=UUID(prescription_id),
            patient_id=UUID(patient_id),
            status=rx_status,
            confirmed_by=body.confirmed_by,
            confirmed_at=confirmed_at,
            schedules=[to_schedule_summary(s) for s in schedules],
        )

    def edit_schedule(
        self,
        schedule_id: str,
        body: ScheduleEditRequest,
        actor: AuthenticatedActor,
    ) -> ActiveScheduleSummary:
        updated = self._repo.update_confirmed_schedule(
            schedule_id=schedule_id,
            actor_user_id=actor.user_id,
            frequency=body.frequency,
            local_times=body.local_times,
            food_instruction=body.food_instruction,
        )
        return to_schedule_summary(updated)
