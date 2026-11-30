"""Prescription review presenter enforcing human confirmation before schedule activation."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from sqlite3 import Error as SQLiteError

from pydantic import ValidationError

from caresaar.core.error.errors import ClientError
from caresaar.core.network.api_client import (
    CaresaarApiClient,
    RemoteExtractionResponse,
    RemotePrescriptionConfirmResponse,
)
from caresaar.data.local.database import LocalDatabase
from caresaar.domain.model.models import ConfirmedMedication, MedicationSchedule

DAILY_FREQUENCIES = {
    "daily": None,
    "once_daily": 1,
    "twice_daily": 2,
    "three_times_daily": 3,
    "four_times_daily": 4,
}
FOOD_INSTRUCTIONS = ("before_food", "after_food", "with_food", "any")


def parse_review_date(value: str) -> date | None:
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == value else None


class CandidateDecision(str, Enum):
    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"


@dataclass
class EditableMedicationCandidate:
    id: str
    name: str
    strength: str | None
    formulation: str | None
    dose_instruction: str | None
    frequency: str | None
    local_times: list[str]
    food_instruction: str | None
    source_quotes: list[str]
    confidence: float | None
    needs_review: bool
    missing_fields: list[str]
    duration_days: int | None = None
    start_date: str = ""
    end_date: str = ""
    decision: CandidateDecision = CandidateDecision.PENDING

    def schedule_field_errors(self) -> dict[str, str]:
        errors = {
            key: "required_field" for key in ("name", "strength", "formulation", "dose_instruction")
            if not (getattr(self, key) or "").strip()
        }
        if self.frequency not in DAILY_FREQUENCIES:
            errors["frequency"] = "select_frequency"
        expected_count = DAILY_FREQUENCIES.get(self.frequency or "")
        if not self.local_times:
            errors["times"] = "required_field"
        elif any(not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", t) for t in self.local_times):
            errors["times"] = "invalid_time"
        elif len(set(self.local_times)) != len(self.local_times):
            errors["times"] = "duplicate_times"
        elif expected_count is not None and len(self.local_times) != expected_count:
            errors["times"] = "time_count"
        if self.food_instruction not in FOOD_INSTRUCTIONS:
            errors["food_instruction"] = "select_food"
        start = parse_review_date(self.start_date)
        end = parse_review_date(self.end_date)
        if start is None:
            errors["start_date"] = "invalid_date" if self.start_date else "required_field"
        if end is None:
            errors["end_date"] = "invalid_date" if self.end_date else "required_field"
        elif start is not None and end < start:
            errors["end_date"] = "end_before_start"
        return errors


@dataclass
class PrescriptionReviewState:
    prescription_id: str | None = None
    patient_id: str | None = None
    candidates: list[EditableMedicationCandidate] = field(default_factory=list)
    appointments: list[str] = field(default_factory=list)
    tests: list[str] = field(default_factory=list)
    lifestyle_instructions: list[str] = field(default_factory=list)
    is_confirmed: bool = False
    error_message: str | None = None
    error_key: str | None = None


class PrescriptionReviewPresenter:
    """Separates unverified LLM extraction from locally activated medication schedules."""

    def __init__(self, api: CaresaarApiClient, db: LocalDatabase) -> None:
        self._api = api
        self._db = db
        self.state = PrescriptionReviewState()
        self._pending_save: RemotePrescriptionConfirmResponse | None = None

    @property
    def awaiting_local_save(self) -> bool:
        return self._pending_save is not None

    def load_from_extraction(self, extraction: RemoteExtractionResponse) -> PrescriptionReviewState:
        self._pending_save = None
        self.state = PrescriptionReviewState(
            prescription_id=extraction.prescription_id,
            patient_id=extraction.patient_id,
            candidates=[
                EditableMedicationCandidate(
                    id=m.id,
                    name=m.name if "name" not in m.missing_fields else "",
                    strength=m.strength if "strength" not in m.missing_fields else None,
                    formulation=m.formulation if "formulation" not in m.missing_fields else None,
                    dose_instruction=(
                        m.dose_instruction if "dose_instruction" not in m.missing_fields else None
                    ),
                    frequency=m.frequency if "frequency" not in m.missing_fields else None,
                    local_times=list(m.times) if "times" not in m.missing_fields else [],
                    food_instruction=(
                        m.food_instruction if "food_instruction" not in m.missing_fields else None
                    ),
                    source_quotes=list(m.source_quotes),
                    confidence=m.confidence,
                    needs_review=m.needs_review,
                    missing_fields=list(m.missing_fields),
                    duration_days=m.duration_days if "duration_days" not in m.missing_fields else None,
                    decision=CandidateDecision.PENDING,
                )
                for m in extraction.medications
            ],
            appointments=list(extraction.payload.appointments),
            tests=list(extraction.payload.tests),
            lifestyle_instructions=list(extraction.payload.lifestyle_instructions),
            is_confirmed=(extraction.prescription_status == "CONFIRMED"),
        )
        return self.state

    def run_extraction(
        self, consultation_id: str, *, patient_id: str | None = None
    ) -> PrescriptionReviewState:
        self.state = PrescriptionReviewState()
        self._pending_save = None
        try:
            extraction = self._api.extract_consultation(consultation_id)
            if extraction.consultation_id != consultation_id or (
                patient_id is not None and extraction.patient_id != patient_id
            ):
                self.state.error_key = "consultation_mismatch"
                self.state.error_message = "This consultation does not match the current profile."
                return self.state
            return self.load_from_extraction(extraction)
        except ClientError as exc:
            self.state.error_key = exc.kind.value
            self.state.error_message = exc.message
        except ValidationError:
            self.state.error_key = "invalid_response"
            self.state.error_message = "Could not read the extraction response."
        return self.state

    def edit_candidate(
        self,
        candidate_id: str,
        *,
        name: str | None = None,
        strength: str | None = None,
        formulation: str | None = None,
        dose_instruction: str | None = None,
        frequency: str | None = None,
        local_times: list[str] | None = None,
        food_instruction: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        decision: CandidateDecision | None = None,
    ) -> EditableMedicationCandidate:
        for item in self.state.candidates:
            if item.id == candidate_id:
                if name is not None:
                    item.name = name
                if strength is not None:
                    item.strength = strength
                if formulation is not None:
                    item.formulation = formulation
                if dose_instruction is not None:
                    item.dose_instruction = dose_instruction
                if frequency is not None:
                    item.frequency = frequency
                if local_times is not None:
                    item.local_times = list(local_times)
                if food_instruction is not None:
                    item.food_instruction = food_instruction
                if start_date is not None:
                    item.start_date = start_date
                if end_date is not None:
                    item.end_date = end_date
                if decision is not None:
                    item.decision = decision
                if self.state.error_key in ("decide_each", "accept_one", "incomplete_schedule"):
                    self._validate_review()
                return item
        raise KeyError(f"Candidate medication not found: {candidate_id}")

    def _validate_review(self) -> bool:
        accepted = [c for c in self.state.candidates if c.decision == CandidateDecision.ACCEPTED]
        if any(c.decision == CandidateDecision.PENDING for c in self.state.candidates):
            self.state.error_key = "decide_each"
            self.state.error_message = "Review or reject each medication before approving."
        elif not accepted:
            self.state.error_key = "accept_one"
            self.state.error_message = "Include at least one reviewed medication before approving."
        elif any(c.schedule_field_errors() for c in accepted):
            self.state.error_key = "incomplete_schedule"
            self.state.error_message = "Complete the highlighted medication and schedule fields before approving."
        else:
            self.state.error_key = None
            self.state.error_message = None
        return self.state.error_key is None

    def confirm_and_activate(
        self,
        *,
        confirmed_by: str,
        timezone_name: str = "Asia/Kolkata",
    ) -> RemotePrescriptionConfirmResponse | None:
        self.state.error_message = None
        self.state.error_key = None
        if self.state.is_confirmed or not self.state.prescription_id or not self.state.patient_id:
            return None
        if self._pending_save is not None:
            return self._persist_confirmation(self._pending_save)

        if not self._validate_review():
            return None

        accepted = [
            c for c in self.state.candidates if c.decision == CandidateDecision.ACCEPTED
        ]
        med_payloads: list[dict[str, object]] = []
        for c in accepted:
            med_payloads.append(
                {
                    "medication_id": c.id,
                    "name": c.name,
                    "strength": c.strength,
                    "formulation": c.formulation,
                    "dose_instruction": c.dose_instruction,
                    "frequency": c.frequency,
                    "local_times": c.local_times,
                    "food_instruction": c.food_instruction,
                    "start_date": c.start_date,
                    "end_date": c.end_date,
                    "timezone": timezone_name,
                }
            )

        try:
            response = self._api.confirm_prescription(
                prescription_id=self.state.prescription_id,
                confirmed_by=confirmed_by,
                medications=med_payloads,
            )
        except ClientError as exc:
            self.state.error_key = exc.kind.value
            self.state.error_message = exc.message
            return None
        except ValidationError:
            self.state.error_key = "invalid_response"
            self.state.error_message = "Could not read the approved schedule response."
            return None

        expected_dates = {
            c.id: (date.fromisoformat(c.start_date), date.fromisoformat(c.end_date))
            for c in accepted
        }
        actual_dates = {s.medication_id: (s.start_date, s.end_date) for s in response.schedules}
        if (
            response.status != "CONFIRMED"
            or response.patient_id != self.state.patient_id
            or response.prescription_id != self.state.prescription_id
            or len(response.schedules) != len(accepted)
            or actual_dates != expected_dates
            or any(not s.is_active or s.timezone != timezone_name for s in response.schedules)
        ):
            self.state.error_key = "invalid_response"
            self.state.error_message = "The approved schedules did not match this review."
            return None
        self._pending_save = response
        return self._persist_confirmation(response)

    def _persist_confirmation(
        self, response: RemotePrescriptionConfirmResponse
    ) -> RemotePrescriptionConfirmResponse | None:
        source_by_med = {c.id: " | ".join(c.source_quotes) for c in self.state.candidates}
        records: list[tuple[ConfirmedMedication, MedicationSchedule]] = []
        for sched in response.schedules:
            med = ConfirmedMedication(
                id=sched.medication_id,
                patient_id=response.patient_id,
                prescription_id=response.prescription_id,
                name=sched.name,
                strength=sched.strength,
                formulation=sched.formulation,
                dose_instruction=sched.dose_instruction,
                source_quote=source_by_med.get(sched.medication_id, ""),
                confirmed_at_utc=sched.confirmed_at,
            )
            local_sched = MedicationSchedule(
                id=sched.id,
                medication_id=sched.medication_id,
                patient_id=response.patient_id,
                frequency=sched.frequency,
                local_times=tuple(sched.local_times),
                food_instruction=sched.food_instruction,
                start_date=sched.start_date,
                end_date=sched.end_date,
                timezone=sched.timezone,
                is_active=sched.is_active,
                schedule_version=sched.schedule_version,
                confirmed_at_utc=sched.confirmed_at,
            )
            records.append((med, local_sched))

        try:
            self._db.save_confirmed_schedules(records)
        except SQLiteError:
            self.state.error_key = "local_save_failed"
            self.state.error_message = "Approved on the server. Retry saving the schedules on this phone."
            return None

        self._pending_save = None
        self.state.is_confirmed = True
        return response
