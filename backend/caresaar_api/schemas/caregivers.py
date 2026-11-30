"""Schemas for caregiver configuration, WhatsApp test send, and status webhook callbacks."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from caresaar_api.schemas.contracts import StrictModel


class CaregiverResponse(BaseModel):
    id: UUID
    patient_id: UUID
    display_name: str
    phone_e164: str
    is_primary: bool
    whatsapp_opt_in_at: datetime | None = None
    created_at: datetime


class WhatsAppTestRequest(StrictModel):
    patient_id: UUID
    task_label: str = Field(default="Test Medication Reminder", min_length=1, max_length=120)
    scheduled_time_label: str = Field(default="08:30 PM", min_length=1, max_length=64)


class WhatsAppTestResponse(BaseModel):
    accepted: bool
    request_status: str
    provider_message_id: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    note: str = (
        "Accepted indicates the provider API accepted the request; delivery is confirmed only "
        "via status webhook callbacks."
    )


class NotificationAttemptResponse(BaseModel):
    mocked: bool = False
    id: UUID
    reminder_event_id: UUID
    channel: str
    provider_message_id: str | None = None
    request_status: str
    delivery_status: str | None = None
    attempted_at: datetime
    error_code: str | None = None


class WhatsAppWebhookAck(BaseModel):
    processed_statuses: int
    raw_entries_seen: int = 0
    details: list[dict[str, Any]] = Field(default_factory=list)
