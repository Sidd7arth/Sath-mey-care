"""Caregiver configuration, WhatsApp test, and webhook callback routes."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import PlainTextResponse

from caresaar_api.controllers.caregiver_controller import CaregiverController
from caresaar_api.middleware.auth import AuthenticatedActor, require_authenticated_actor
from caresaar_api.schemas.caregivers import (
    CaregiverResponse,
    NotificationAttemptResponse,
    WhatsAppTestRequest,
    WhatsAppTestResponse,
    WhatsAppWebhookAck,
)
from caresaar_api.schemas.contracts import CaregiverCreate

router = APIRouter(prefix="/api/v1", tags=["caregivers"])


def get_caregiver_controller(request: Request) -> CaregiverController:
    return request.app.state.caregiver_controller  # type: ignore[no-any-return]


@router.post("/caregivers", response_model=CaregiverResponse, status_code=status.HTTP_201_CREATED)
async def register_primary_caregiver(
    body: CaregiverCreate,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[CaregiverController, Depends(get_caregiver_controller)],
) -> CaregiverResponse:
    return controller.upsert_caregiver(body, actor)


@router.get("/patients/{patient_id}/caregiver", response_model=CaregiverResponse)
async def get_primary_caregiver(
    patient_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[CaregiverController, Depends(get_caregiver_controller)],
) -> CaregiverResponse:
    return controller.get_primary_caregiver(str(patient_id), actor)


@router.get(
    "/patients/{patient_id}/notifications",
    response_model=list[NotificationAttemptResponse],
)
async def list_patient_notifications(
    patient_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[CaregiverController, Depends(get_caregiver_controller)],
) -> list[NotificationAttemptResponse]:
    return controller.list_notification_attempts(str(patient_id), actor)


@router.post("/caregivers/whatsapp-test", response_model=WhatsAppTestResponse)
async def send_whatsapp_test(
    body: WhatsAppTestRequest,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[CaregiverController, Depends(get_caregiver_controller)],
) -> WhatsAppTestResponse:
    return await controller.send_whatsapp_test(body, actor)


@router.get("/webhooks/whatsapp", response_class=PlainTextResponse)
async def verify_whatsapp_webhook(
    controller: Annotated[CaregiverController, Depends(get_caregiver_controller)],
    hub_mode: Annotated[str | None, Query(alias="hub.mode")] = None,
    hub_verify_token: Annotated[str | None, Query(alias="hub.verify_token")] = None,
    hub_challenge: Annotated[str | None, Query(alias="hub.challenge")] = None,
) -> str:
    return controller.verify_webhook(hub_mode, hub_verify_token, hub_challenge)


@router.post("/webhooks/whatsapp", response_model=WhatsAppWebhookAck)
async def receive_whatsapp_webhook(
    request: Request,
    controller: Annotated[CaregiverController, Depends(get_caregiver_controller)],
) -> WhatsAppWebhookAck:
    return controller.process_webhook(await request.body(), request.headers.get("X-Hub-Signature-256"))
