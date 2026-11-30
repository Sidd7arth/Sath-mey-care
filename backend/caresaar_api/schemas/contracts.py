"""Typed domain and API request/response contracts (single source of truth)."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from enum import Enum
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

E164_RE = re.compile(r"^\+[1-9][0-9]{6,14}$")
WALL_CLOCK_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class LanguageCode(str, Enum):
    EN = "en"
    HI = "hi"


class TranscriptionStatus(str, Enum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    UNAVAILABLE = "UNAVAILABLE"


class PrescriptionStatus(str, Enum):
    DRAFT = "DRAFT"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    CONFIRMED = "CONFIRMED"
    REJECTED = "REJECTED"
    SUPERSEDED = "SUPERSEDED"


class ReviewStatus(str, Enum):
    NEEDS_REVIEW = "NEEDS_REVIEW"
    CONFIRMED = "CONFIRMED"
    REJECTED = "REJECTED"


class ImageMatchStatus(str, Enum):
    VERIFIED_TEXT_MATCH = "VERIFIED_TEXT_MATCH"
    CANDIDATE = "CANDIDATE"
    UNAVAILABLE = "UNAVAILABLE"
    DEMO = "DEMO"


class ReminderStatus(str, Enum):
    PENDING = "PENDING"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    SNOOZED = "SNOOZED"
    UNCONFIRMED = "UNCONFIRMED"
    CANCELLED = "CANCELLED"


class EscalationStatus(str, Enum):
    NONE = "NONE"
    ELIGIBLE = "ELIGIBLE"
    SUBMITTED = "SUBMITTED"
    SENT = "SENT"
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def validate_iana_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Unknown IANA timezone: {value}") from exc
    return value


class PatientCreate(StrictModel):
    display_name: str = Field(..., min_length=1, max_length=120)
    preferred_language: LanguageCode = LanguageCode.EN
    timezone: str = Field(default="Asia/Kolkata", min_length=1, max_length=64)

    @field_validator("timezone")
    @classmethod
    def _check_timezone(cls, value: str) -> str:
        return validate_iana_timezone(value)


class CaregiverCreate(StrictModel):
    patient_id: UUID
    display_name: str = Field(..., min_length=1, max_length=120)
    phone_e164: str = Field(..., min_length=8, max_length=16)
    is_primary: bool = True
    whatsapp_opt_in_at: AwareDatetime | None = None

    @field_validator("whatsapp_opt_in_at")
    @classmethod
    def _check_recorded_opt_in(cls, value: datetime | None) -> datetime | None:
        if value is not None and value > datetime.now(UTC):
            raise ValueError("WhatsApp opt-in must already be recorded.")
        return value

    @field_validator("phone_e164")
    @classmethod
    def _check_phone(cls, value: str) -> str:
        if not E164_RE.match(value):
            raise ValueError("Phone number must be in E.164 format (e.g. +919876543210)")
        return value


class ConsultationCreate(StrictModel):
    patient_id: UUID
    language_hint: Literal["hi-IN", "en-IN", "hi", "en"] = "hi-IN"
    recorded_at: datetime | None = None


class TranscriptUpdate(StrictModel):
    transcript_text: str = Field(..., min_length=1, max_length=50000)


class ExtractedMedication(StrictModel):
    name: str = Field(..., min_length=1, max_length=200)
    brand_name: str | None = None
    generic_name: str | None = None
    strength: str | None = None
    formulation: str | None = None
    dose_instruction: str | None = None
    frequency: str | None = None
    times: list[str] = Field(default_factory=list)
    food_instruction: Literal["before_food", "after_food", "with_food", "any", "unknown"] | None = None
    duration_days: int | None = Field(default=None, ge=1, le=3650)
    source_quotes: list[str] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    needs_review: bool = True
    missing_fields: list[str] = Field(default_factory=list)

    @field_validator("times")
    @classmethod
    def _check_times(cls, values: list[str]) -> list[str]:
        for t in values:
            if not WALL_CLOCK_RE.match(t):
                raise ValueError(f"Wall-clock time must be HH:MM (24h): {t}")
        return values


class ExtractionPayload(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    language: str = Field(..., min_length=2, max_length=16)
    medications: list[ExtractedMedication] = Field(default_factory=list)
    appointments: list[str] = Field(default_factory=list)
    tests: list[str] = Field(default_factory=list)
    lifestyle_instructions: list[str] = Field(default_factory=list)
    global_warnings: list[str] = Field(default_factory=list)


class ConfirmedMedicationScheduleInput(StrictModel):
    medication_id: UUID | None = None
    name: str = Field(..., min_length=1, max_length=200)
    strength: str | None = None
    formulation: str | None = None
    dose_instruction: str | None = None
    frequency: str = Field(..., min_length=1, max_length=64)
    local_times: list[str] = Field(..., min_length=1)
    food_instruction: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    timezone: str = "Asia/Kolkata"

    @field_validator("local_times")
    @classmethod
    def _check_local_times(cls, values: list[str]) -> list[str]:
        for t in values:
            if not WALL_CLOCK_RE.match(t):
                raise ValueError(f"Wall-clock time must be HH:MM (24h): {t}")
        return values

    @field_validator("timezone")
    @classmethod
    def _check_tz(cls, value: str) -> str:
        return validate_iana_timezone(value)


class PrescriptionConfirmRequest(StrictModel):
    confirmed_by: str = Field(..., min_length=1, max_length=120)
    medications: list[ConfirmedMedicationScheduleInput] = Field(..., min_length=1)


class MedicationSearchRequest(StrictModel):
    name: str = Field(..., min_length=1, max_length=200)
    strength: str | None = None
    formulation: str | None = None


class MedicationCandidate(StrictModel):
    name: str
    brand_name: str | None = None
    generic_name: str | None = None
    strength: str | None = None
    formulation: str | None = None
    source: str
    source_url: str | None = None
    retrieved_at_utc: datetime
    image_url: str | None = None
    match_status: ImageMatchStatus


class ReminderEventSyncItem(StrictModel):
    event_id: UUID
    patient_id: UUID
    schedule_id: UUID
    scheduled_at_utc: AwareDatetime
    scheduled_local_time: str = Field(..., min_length=1, max_length=64)
    status: ReminderStatus
    acknowledged_at: AwareDatetime | None = None
    snoozed_until: AwareDatetime | None = None
    unconfirmed_at: AwareDatetime | None = None
    idempotency_key: str = Field(..., min_length=8, max_length=128)


class ReminderEventSyncRequest(StrictModel):
    events: list[ReminderEventSyncItem] = Field(..., min_length=1, max_length=200)
