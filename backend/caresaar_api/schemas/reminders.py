"""API schemas for schedule retrieval and idempotent reminder event synchronization."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field

from caresaar_api.schemas.contracts import EscalationStatus, ReminderStatus
from caresaar_api.schemas.prescriptions import ActiveScheduleSummary


class PatientScheduleResponse(BaseModel):
    patient_id: UUID
    schedules: list[ActiveScheduleSummary]


class ReminderEventSyncResponseItem(BaseModel):
    id: UUID
    patient_id: UUID
    schedule_id: UUID
    scheduled_at_utc: datetime
    scheduled_local_time: str
    status: ReminderStatus
    acknowledged_at: datetime | None = None
    snoozed_until: datetime | None = None
    unconfirmed_at: datetime | None = None
    escalation_status: EscalationStatus
    idempotency_key: str
    updated_at: datetime


class ReminderEventSyncResponse(BaseModel):
    synced_count: int
    events: list[ReminderEventSyncResponseItem]


class ScheduleTtsRequest(BaseModel):
    local_time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    language: Literal["en", "hi", "en-IN", "hi-IN"] = "hi-IN"


class ScheduleTtsResponse(BaseModel):
    local_time: str
    schedule_id: UUID
    schedule_version: int
    phrase_hash: str
    announcement_text: str
    language_code: str
    voice_name: str
    audio_encoding: str
    audio_base64: str | None = None
    available: bool
    error_code: str | None = None
    error_message: str | None = None

class DemoApproval(BaseModel):
    occurrence_id: UUID
    scheduled_at: AwareDatetime
    approved_at: AwareDatetime


class DemoBinding(BaseModel):
    patient_id: UUID
    schedule_id: UUID
    event_id: UUID
