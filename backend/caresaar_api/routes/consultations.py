"""Consultation, audio upload, and transcript routes."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status

from caresaar_api.controllers.consultation_controller import ConsultationController
from caresaar_api.middleware.auth import AuthenticatedActor, require_authenticated_actor
from caresaar_api.middleware.rate_limit import SlidingWindowRateLimiter
from caresaar_api.middleware.upload_validation import read_audio_form
from caresaar_api.schemas.consultations import (
    AudioUploadResponse,
    ConsultationResponse,
    PatientResponse,
    TranscriptHistoryResponse,
    TranscriptResponse,
)
from caresaar_api.schemas.contracts import ConsultationCreate, PatientCreate, TranscriptUpdate

router = APIRouter(prefix="/api/v1", tags=["consultations"])

_upload_rate_limiter = SlidingWindowRateLimiter(max_requests=30, window_seconds=60)


def get_consultation_controller(request: Request) -> ConsultationController:
    return request.app.state.consultation_controller  # type: ignore[no-any-return]


@router.post("/patients", response_model=PatientResponse, status_code=status.HTTP_201_CREATED)
async def create_patient(
    body: PatientCreate,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[ConsultationController, Depends(get_consultation_controller)],
) -> PatientResponse:
    return controller.create_patient(body, actor)


@router.get("/patients/me", response_model=PatientResponse | None)
async def get_primary_patient(
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[ConsultationController, Depends(get_consultation_controller)],
) -> PatientResponse | None:
    return controller.get_primary_patient(actor)


@router.post("/patients/me", response_model=PatientResponse)
async def set_up_patient(
    body: PatientCreate,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[ConsultationController, Depends(get_consultation_controller)],
) -> PatientResponse:
    return controller.create_patient(body, actor, only_if_missing=True)


@router.post(
    "/consultations",
    response_model=ConsultationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_consultation(
    body: ConsultationCreate,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[ConsultationController, Depends(get_consultation_controller)],
) -> ConsultationResponse:
    return controller.create_consultation(body, actor)


@router.post(
    "/consultations/{consultation_id}/audio",
    response_model=AudioUploadResponse,
    openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
        "type": "object", "required": ["file"], "properties": {"file": {"type": "string", "format": "binary"}},
    }}}}},
)
async def upload_consultation_audio(
    consultation_id: UUID,
    request: Request,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[ConsultationController, Depends(get_consultation_controller)],
) -> AudioUploadResponse:
    _upload_rate_limiter.check(f"audio:{actor.user_id}")
    filename, content_type, payload = await read_audio_form(request)
    return controller.upload_audio(
        consultation_id=str(consultation_id),
        filename=filename,
        content_type=content_type,
        payload=payload,
        actor=actor,
    )


@router.post(
    "/consultations/{consultation_id}/transcribe",
    response_model=TranscriptResponse,
)
async def transcribe_consultation(
    consultation_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[ConsultationController, Depends(get_consultation_controller)],
) -> TranscriptResponse:
    _upload_rate_limiter.check(f"stt:{actor.user_id}")
    return await controller.transcribe(str(consultation_id), actor)


@router.get(
    "/patients/{patient_id}/transcripts", response_model=TranscriptHistoryResponse,
)
async def list_patient_transcripts(
    patient_id: UUID,
    response: Response,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[ConsultationController, Depends(get_consultation_controller)],
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0, le=2**63 - 101)] = 0,
) -> TranscriptHistoryResponse:
    response.headers["Cache-Control"] = "private, no-store"
    return controller.list_transcripts(str(patient_id), actor, limit=limit, offset=offset)


@router.get(
    "/consultations/{consultation_id}/transcript",
    response_model=TranscriptResponse,
)
async def get_consultation_transcript(
    consultation_id: UUID,
    response: Response,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[ConsultationController, Depends(get_consultation_controller)],
) -> TranscriptResponse:
    response.headers["Cache-Control"] = "private, no-store"
    return controller.get_transcript(str(consultation_id), actor)


@router.patch(
    "/consultations/{consultation_id}/transcript",
    response_model=TranscriptResponse,
)
async def patch_consultation_transcript(
    consultation_id: UUID,
    body: TranscriptUpdate,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[ConsultationController, Depends(get_consultation_controller)],
) -> TranscriptResponse:
    return controller.patch_transcript(str(consultation_id), body.transcript_text, actor)
