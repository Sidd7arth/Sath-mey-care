"""Tests for client PrescriptionReviewPresenter blocking unconfirmed or incomplete schedules."""

from __future__ import annotations

import asyncio
import json
from datetime import date

import flet as ft
import httpx
import pytest

from caresaar.core.network.api_client import CaresaarApiClient, RemoteExtractionResponse
from caresaar.data.local.database import LocalDatabase
from caresaar.domain.model.models import PatientProfile
from caresaar.feature.medicines.presenter import MedicinesPresenter
from caresaar.feature.prescriptionreview.android_view import PrescriptionReviewView
from caresaar.feature.prescriptionreview.presenter import (
    CandidateDecision,
    PrescriptionReviewPresenter,
)
from caresaar.feature.prescriptionreview.strings import HI


def _sample_extraction() -> RemoteExtractionResponse:
    return RemoteExtractionResponse.model_validate(
        {
            "consultation_id": "c-1",
            "prescription_id": "rx-1",
            "patient_id": "pat-1",
            "prescription_status": "NEEDS_REVIEW",
            "provider_name": "gemini",
            "model_name": "gemini-2.5-flash",
            "schema_version": "1.0",
            "payload": {
                "schema_version": "1.0",
                "language": "hi-IN",
                "medications": [],
                "appointments": [],
                "tests": [],
                "lifestyle_instructions": [],
                "global_warnings": [],
            },
            "medications": [
                {
                    "id": "med-1",
                    "name": "Dolo",
                    "strength": "650 mg",
                    "formulation": "tablet",
                    "dose_instruction": None,
                    "frequency": None,
                    "times": [],
                    "food_instruction": "after_food",
                    "duration_days": 2,
                    "source_quotes": ["Bukhar aane par Dolo 650 mg"],
                    "confidence": 0.88,
                    "needs_review": True,
                    "missing_fields": ["frequency", "times"],
                    "review_status": "NEEDS_REVIEW",
                }
            ],
            "updated_at": "2026-11-30T00:00:00Z",
        }
    )


def test_review_presenter_blocks_incomplete_or_unaccepted_confirmation() -> None:
    confirm_called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal confirm_called
        if request.url.path == "/api/v1/prescriptions/rx-1/confirm":
            confirm_called = True
            [sent] = json.loads(request.content)["medications"]
            assert sent["dose_instruction"] == "1 tablet"
            assert sent["start_date"] == "2026-11-30"
            assert sent["end_date"] == "2026-12-01"
            return httpx.Response(
                200,
                json={
                    "prescription_id": "rx-1",
                    "patient_id": "pat-1",
                    "status": "CONFIRMED",
                    "confirmed_by": "Ananya",
                    "confirmed_at": "2026-11-30T00:05:00Z",
                    "schedules": [
                        {
                            "id": "sched-1",
                            "medication_id": "med-1",
                            "name": "Dolo",
                            "strength": "650 mg",
                            "formulation": "tablet",
                            "dose_instruction": "1 tablet",
                            "frequency": "twice_daily",
                            "local_times": ["09:00", "21:00"],
                            "food_instruction": "after_food",
                            "start_date": "2026-11-30",
                            "end_date": "2026-12-01",
                            "timezone": "Asia/Kolkata",
                            "is_active": True,
                            "schedule_version": 1,
                            "confirmed_at": "2026-11-30T00:05:00Z",
                        }
                    ],
                },
            )
        return httpx.Response(404)

    db = LocalDatabase(":memory:")
    try:
        db.upsert_patient(PatientProfile(id="pat-1", display_name="Ramesh"))
        presenter = PrescriptionReviewPresenter(
            api=CaresaarApiClient(transport=httpx.MockTransport(handler)),
            db=db,
        )
        presenter.load_from_extraction(_sample_extraction())

        # Cannot confirm when nothing accepted
        assert presenter.confirm_and_activate(confirmed_by="Ananya") is None
        assert not confirm_called

        # Accept without filling missing frequency/times -> still blocked
        presenter.edit_candidate("med-1", decision=CandidateDecision.ACCEPTED)
        assert presenter.confirm_and_activate(confirmed_by="Ananya") is None
        assert not confirm_called

        # Fill missing fields -> confirms and saves to local SQLite
        presenter.edit_candidate(
            "med-1",
            dose_instruction="1 tablet",
            frequency="twice_daily",
            local_times=["09:00", "21:00"],
            start_date="2026-11-30",
            end_date="2026-12-01",
        )
        res = presenter.confirm_and_activate(confirmed_by="Ananya")
        assert res is not None
        assert confirm_called is True
        assert presenter.state.is_confirmed is True
        [schedule] = db.list_active_schedules("pat-1")
        assert schedule.end_date == date(2026, 12, 1)
    finally:
        db.close()


def test_android_review_passes_saved_ids_after_explicit_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extraction = _sample_extraction()
    extraction.medications.append(extraction.medications[0].model_copy(update={"id": "med-2"}))
    approved_ids: list[tuple[str, ...]] = []
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/extract"):
            return httpx.Response(200, content=extraction.model_dump_json())
        if request.url.path.endswith("/medications/search"):
            assert json.loads(request.content) == {
                "name": "Dolo", "strength": "650 mg", "formulation": "tablet",
            }
            return httpx.Response(200, json={
                "provider_status": "not_configured", "is_demo": False,
                "warnings": [], "candidates": [],
            })
        [medication] = json.loads(request.content)["medications"]
        assert medication["medication_id"] == "med-1"
        assert medication["dose_instruction"] == "1 tablet"
        assert medication["end_date"] == "2026-12-01"
        now = "2026-11-30T00:05:00Z"
        return httpx.Response(200, json={
            "prescription_id": "rx-1", "patient_id": "pat-1", "status": "CONFIRMED",
            "confirmed_by": "Test patient", "confirmed_at": now,
            "schedules": [{**medication, "id": "sched-1", "is_active": True,
                           "schedule_version": 1, "confirmed_at": now}],
        })

    def update(_control: ft.Column) -> None:
        pass

    async def back() -> None:
        pass

    db = LocalDatabase(":memory:")
    patient = PatientProfile(id="pat-1", display_name="Test patient", preferred_language="hi")
    db.upsert_patient(patient)

    async def saved(ids: tuple[str, ...]) -> None:
        assert [row.id for row in db.list_active_schedules(patient.id)] == list(ids)
        approved_ids.append(ids)

    async def click(column: ft.Column, label: str) -> None:
        [button] = [control for control in column.controls
                    if isinstance(control, (ft.FilledButton, ft.OutlinedButton))
                    and control.content == HI[label]]
        assert button.on_click is not None
        await button.on_click()  # type: ignore[call-arg]

    async def exercise() -> None:
        api = CaresaarApiClient(transport=httpx.MockTransport(handler))
        review = PrescriptionReviewPresenter(api, db)
        view = PrescriptionReviewView("c-1", patient, "hi", review, MedicinesPresenter(api), back, saved)
        form = view.control.controls[1]
        assert isinstance(form, ft.Column)
        await click(form, "extract")
        first, second = form.controls[:2]
        assert isinstance(first, ft.Container) and isinstance(first.content, ft.Column)
        assert isinstance(second, ft.Container) and isinstance(second.content, ft.Column)
        assert any(isinstance(control, ft.Text) and control.value == "Bukhar aane par Dolo 650 mg"
                   for control in first.content.controls)
        await click(first.content, "lookup")
        [details] = [control for control in first.content.controls if isinstance(control, ft.Column)]
        [lookup_result] = details.controls
        assert isinstance(lookup_result, ft.Column)
        status, placeholder = lookup_result.controls
        assert isinstance(status, ft.Text) and status.value == HI["lookup_not_configured"]
        assert isinstance(placeholder, ft.Container) and isinstance(placeholder.content, ft.Text)
        assert placeholder.content.value == HI["no_image"]
        for control in first.content.controls:
            if isinstance(control, ft.TextField):
                values = {HI["dose_instruction"]: "1 tablet", HI["times"]: "09:00",
                          HI["start_date"]: "2026-11-30"}
                if control.label in values:
                    control.value = values[control.label]
            if isinstance(control, ft.Dropdown) and control.label == HI["frequency"]:
                control.value = "once_daily"
        await click(first.content, "use_duration")
        await click(first.content, "include")
        await click(form, "approve")
        assert calls == ["/api/v1/consultations/c-1/extract", "/api/v1/medications/search"]
        assert not approved_ids

        await click(second.content, "reject")
        await click(form, "approve")
        assert calls[-1] == "/api/v1/prescriptions/rx-1/confirm"
        assert approved_ids == [("sched-1",)]

    monkeypatch.setattr(ft.Column, "update", update)
    try:
        asyncio.run(exercise())
    finally:
        db.close()
