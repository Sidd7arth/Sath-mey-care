"""Schedule retrieval and reminder event synchronization routes."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from caresaar_api.controllers.reminder_controller import ReminderController
from caresaar_api.middleware.auth import AuthenticatedActor, require_authenticated_actor
from caresaar_api.schemas.contracts import ReminderEventSyncRequest
from caresaar_api.schemas.reminders import (
    DemoApproval,
    DemoBinding,
    PatientScheduleResponse,
    ReminderEventSyncResponse,
    ScheduleTtsRequest,
    ScheduleTtsResponse,
)

router = APIRouter(prefix="/api/v1", tags=["reminders"])


def get_reminder_controller(request: Request) -> ReminderController:
    return request.app.state.reminder_controller  # type: ignore[no-any-return]


@router.get("/patients/{patient_id}/schedule", response_model=PatientScheduleResponse)
async def get_patient_schedule(
    patient_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[ReminderController, Depends(get_reminder_controller)],
) -> PatientScheduleResponse:
    return controller.get_patient_schedule(str(patient_id), actor)


@router.post("/reminder-events", response_model=ReminderEventSyncResponse)
async def sync_reminder_events(
    body: ReminderEventSyncRequest,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[ReminderController, Depends(get_reminder_controller)],
) -> ReminderEventSyncResponse:
    return await controller.sync_reminder_events(body, actor)


@router.get("/patients/{patient_id}/reminder-events", response_model=ReminderEventSyncResponse)
async def list_patient_reminder_events(
    patient_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[ReminderController, Depends(get_reminder_controller)],
) -> ReminderEventSyncResponse:
    return controller.list_patient_events(str(patient_id), actor)


@router.post("/schedules/{schedule_id}/tts", response_model=ScheduleTtsResponse)
async def synthesize_schedule_tts(
    schedule_id: UUID,
    body: ScheduleTtsRequest,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[ReminderController, Depends(get_reminder_controller)],
) -> ScheduleTtsResponse:
    return await controller.synthesize_schedule_tts(str(schedule_id), body, actor)

@router.post("/development/reminder-demo/approval", response_model=DemoBinding)
async def bind_demo_approval(
    body: DemoApproval,
    actor: Annotated[AuthenticatedActor, Depends(require_authenticated_actor)],
    controller: Annotated[ReminderController, Depends(get_reminder_controller)],
) -> DemoBinding:
    return controller.bind_demo_approval(body, actor)
