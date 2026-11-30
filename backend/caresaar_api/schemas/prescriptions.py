"""Schemas for structured extraction results and human prescription confirmation."""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel

from caresaar_api.schemas.contracts import (
    ExtractionPayload,
    PrescriptionStatus,
    ReviewStatus,
)


class ExtractedMedicationCandidateResponse(BaseModel):
    id: UUID
    name: str
    brand_name: str | None = None
    generic_name: str | None = None
    strength: str | None = None
    formulation: str | None = None
    dose_instruction: str | None = None
    frequency: str | None = None
    times: list[str]
    food_instruction: str | None = None
    duration_days: int | None = None
    source_quotes: list[str]
    confidence: float | None = None
    needs_review: bool
    missing_fields: list[str]
    review_status: ReviewStatus


class ExtractionResponse(BaseModel):
    consultation_id: UUID
    prescription_id: UUID
    patient_id: UUID
    prescription_status: PrescriptionStatus
    provider_name: str
    model_name: str
    schema_version: str
    payload: ExtractionPayload
    medications: list[ExtractedMedicationCandidateResponse]
    updated_at: datetime


class ActiveScheduleSummary(BaseModel):
    id: UUID
    medication_id: UUID
    name: str
    strength: str | None = None
    formulation: str | None = None
    dose_instruction: str | None = None
    frequency: str
    local_times: list[str]
    food_instruction: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    timezone: str
    is_active: bool
    schedule_version: int
    confirmed_at: datetime


class PrescriptionConfirmResponse(BaseModel):
    prescription_id: UUID
    patient_id: UUID
    status: PrescriptionStatus
    confirmed_by: str
    confirmed_at: datetime
    schedules: list[ActiveScheduleSummary]
