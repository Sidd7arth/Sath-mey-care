"""Tests for client PrescriptionReviewPresenter blocking unconfirmed or incomplete schedules."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import date, time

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
        assert presenter.state.error_key is None and not confirm_called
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
    dialogs: list[ft.DialogControl] = []

    class Page:
        def show_dialog(self, dialog: ft.DialogControl) -> None:
            dialogs.append(dialog)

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

    def walk(control: ft.Control) -> Iterator[ft.Control]:
        yield control
        if isinstance(control, ft.Column):
            for child in control.controls:
                yield from walk(child)
        if isinstance(control, (ft.Container, ft.Semantics)) and control.content is not None:
            yield from walk(control.content)

    async def click(screen: ft.Control, label: str) -> None:
        [button] = [control for control in walk(screen)
                    if isinstance(control, (ft.FilledButton, ft.OutlinedButton))
                    and control.content == HI[label]]
        assert button.min_height is not None and button.min_height >= 48
        assert button.on_click is not None
        await button.on_click()  # type: ignore[call-arg]

    async def exercise() -> None:
        api = CaresaarApiClient(transport=httpx.MockTransport(handler))
        review = PrescriptionReviewPresenter(api, db)
        view = PrescriptionReviewView("c-1", patient, "hi", review, MedicinesPresenter(api), back, saved)
        [form] = [control for control in view.control.controls if isinstance(control, ft.Column)]
        await click(form, "extract")
        first, second = form.controls[:2]
        assert isinstance(first, ft.Container) and isinstance(first.content, ft.Column)
        assert isinstance(second, ft.Container) and isinstance(second.content, ft.Column)
        assert any(isinstance(control, ft.Text) and control.value == "Bukhar aane par Dolo 650 mg"
                   for control in walk(first))
        await click(first, "lookup")
        text = {control.value for control in walk(first) if isinstance(control, ft.Text)}
        assert HI["lookup_not_configured"] in text
        assert HI["no_image"] in text
        fields = {control.label: control for control in walk(first) if isinstance(control, ft.TextField)}
        dropdowns = {control.label: control for control in walk(first) if isinstance(control, ft.Dropdown)}
        dose, times = fields[HI["dose_instruction"]], fields[HI["times"]]
        frequency, food = dropdowns[HI["frequency"]], dropdowns[HI["food_instruction"]]
        await click(first, "include")
        assert dose.error == HI["required_field"] and frequency.error_text
        assert fields[HI["strength"]].error is None and food.error_text is None
        dose.value = "1 tablet"
        assert dose.on_change is not None
        await dose.on_change(ft.Event(control=dose, name="change"))
        assert dose.error is None and times.error is not None
        assert food.on_select is not None
        food.value = None
        await food.on_select(ft.Event(control=food, name="select"))
        assert food.error_text == HI["select_food"]
        food.value = "after_food"
        await food.on_select(ft.Event(control=food, name="select"))
        assert food.error_text is None
        frequency.value = "twice_daily"
        assert frequency.on_select is not None
        await frequency.on_select(ft.Event(control=frequency, name="select"))
        assert frequency.error_text is None
        await click(first, "add_time")
        time_picker = dialogs.pop()
        assert isinstance(time_picker, ft.TimePicker) and time_picker.on_change is not None
        time_picker.value = time(9)
        await time_picker.on_change()  # type: ignore[call-arg]
        assert times.error == HI["time_count"].format(count=2)
        frequency.value = "once_daily"
        await frequency.on_select(ft.Event(control=frequency, name="select"))
        assert times.error is None
        assert times.on_change is not None
        for entered, expected in (("9:00", "invalid_time"), ("09:00, 09:00", "duplicate_times")):
            times.value = entered
            await times.on_change(ft.Event(control=times, name="change"))
            assert times.error == HI[expected]
        times.value = "09:00"
        await times.on_change(ft.Event(control=times, name="change"))
        assert times.error is None
        await click(first, "pick_start_date")
        date_picker = dialogs.pop()
        assert isinstance(date_picker, ft.DatePicker) and date_picker.on_change is not None
        date_picker.value = date(2026, 11, 30)
        await date_picker.on_change()  # type: ignore[call-arg]
        start, end = fields[HI["start_date"]], fields[HI["end_date"]]
        assert start.error is None and end.error == HI["required_field"]
        assert end.on_change is not None
        for entered, expected in (("2026-02-31", "invalid_date"), ("2026-11-29", "end_before_start")):
            end.value = entered
            await end.on_change(ft.Event(control=end, name="change"))
            assert end.error == HI[expected]
        await click(first, "use_duration")
        assert end.error is None and not approved_ids
        await click(first, "include")
        assert any(isinstance(control, ft.Text) and control.visible and control.value == (
            "1 tablet • 09:00\n2026-11-30 से 2026-12-01 तक"
        ) for control in first.content.controls)
        await click(form, "approve")
        assert calls == ["/api/v1/consultations/c-1/extract", "/api/v1/medications/search"]
        assert not approved_ids

        await click(second, "reject")
        assert review.state.error_key is None
        assert not any(isinstance(c, ft.Text) and c.value == HI["decide_each"] for c in walk(view.control))
        await click(form, "approve")
        assert calls[-1] == "/api/v1/prescriptions/rx-1/confirm"
        assert approved_ids == [("sched-1",)]

    monkeypatch.setattr(ft.Column, "update", update)
    monkeypatch.setattr(ft.Column, "page", property(lambda _control: Page()))
    try:
        asyncio.run(exercise())
    finally:
        db.close()
