"""Flet review screen for a consultation with a reviewed transcript."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from sqlite3 import Error as SQLiteError
from uuid import UUID

import flet as ft

from caresaar.core.error.errors import ClientError
from caresaar.core.ui.theme import DEFAULT_THEME
from caresaar.domain.model.models import PatientProfile
from caresaar.feature.medicines.android_view import medicine_details
from caresaar.feature.medicines.presenter import MedicinesPresenter
from caresaar.feature.prescriptionreview.presenter import (
    DAILY_FREQUENCIES,
    FOOD_INSTRUCTIONS,
    CandidateDecision,
    EditableMedicationCandidate,
    PrescriptionReviewPresenter,
)
from caresaar.feature.prescriptionreview.strings import EN, HI

REVIEW_ROUTE_PREFIX = "/prescription-review/"
SchedulesSaved = Callable[[tuple[str, ...]], Awaitable[None]]


def prescription_review_route(consultation_id: str) -> str:
    """Part 1 navigates here after saving its reviewed transcript."""
    return f"{REVIEW_ROUTE_PREFIX}{UUID(consultation_id)}"


class PrescriptionReviewView:
    def __init__(
        self,
        consultation_id: str,
        patient: PatientProfile,
        language: str,
        review: PrescriptionReviewPresenter,
        medicines: MedicinesPresenter,
        on_back: Callable[[], Awaitable[None]],
        on_schedules_saved: SchedulesSaved,
    ) -> None:
        self._consultation_id = consultation_id
        self._patient = patient
        self._review = review
        self._medicines = medicines
        self._strings = HI if language == "hi" else EN
        self._on_schedules_saved = on_schedules_saved
        self._collect_edits: list[Callable[[], None]] = []
        self.busy = False
        self._form = ft.Column(spacing=18, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self._feedback = ft.Text(size=17, color=DEFAULT_THEME.error_fg)
        self._progress = ft.Text(size=18, visible=False)
        self._back = ft.OutlinedButton(
            self._strings["back"], height=DEFAULT_THEME.button_min_height_px, on_click=on_back
        )
        self.control = ft.Column(
            controls=[
                ft.Text(self._strings["title"], size=28, weight=ft.FontWeight.BOLD),
                self._form,
                ft.Semantics(content=self._progress, live_region=True),
                ft.Semantics(content=self._feedback, live_region=True),
                self._back,
            ],
            spacing=16,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self._render_form()

    def _button(self, label: str, action: Callable[[], Awaitable[None]]) -> ft.Button:
        return ft.FilledButton(
            self._strings[label], height=DEFAULT_THEME.button_min_height_px, on_click=action
        )

    def _render_form(self) -> None:
        state = self._review.state
        strings = self._strings
        self._collect_edits.clear()
        if state.is_confirmed:
            self._form.controls = [ft.Text(strings["already_approved"], size=18)]
        elif not state.prescription_id:
            self._form.controls = [self._button("extract", self._extract)]
        elif not state.candidates:
            self._form.controls = [ft.Text(strings["no_medicines"], size=18)]
        else:
            self._form.controls = [
                self._candidate_card(candidate) for candidate in state.candidates
            ]
            self._form.controls.extend([
                ft.Text(strings["timezone"].format(timezone=self._patient.timezone), size=17),
                self._button("approve", self._approve),
            ])

    def _set_busy(self, label: str | None) -> None:
        self.busy = label is not None
        self._form.disabled = self.busy
        self._back.disabled = self.busy
        self._progress.visible = self.busy
        self._progress.value = self._strings[label] if label else ""
        self.control.update()

    def _show_review_error(self) -> None:
        state = self._review.state
        self._feedback.value = self._strings.get(state.error_key or "", state.error_message or "")

    async def _extract(self) -> None:
        if self.busy:
            return
        self._feedback.value = ""
        self._set_busy("extracting")
        try:
            await asyncio.to_thread(
                self._review.run_extraction, self._consultation_id, patient_id=self._patient.id
            )
            self._render_form()
            self._show_review_error()
        finally:
            self._set_busy(None)

    async def _approve(self) -> None:
        if self.busy:
            return
        for collect in self._collect_edits:
            collect()
        self._feedback.value = ""
        self._set_busy("approving")
        try:
            result = await asyncio.to_thread(
                self._review.confirm_and_activate,
                confirmed_by=self._patient.display_name,
                timezone_name=self._patient.timezone,
            )
            if result is None:
                if self._review.awaiting_local_save:
                    self._form.controls = [self._button("retry_save", self._approve)]
                    self._collect_edits.clear()
                self._show_review_error()
                return

            self._form.controls = [ft.Text(self._strings["saved"], size=20)]
            self._collect_edits.clear()
            try:
                await self._on_schedules_saved(tuple(schedule.id for schedule in result.schedules))
            except (ClientError, OSError, RuntimeError, SQLiteError, TypeError, ValueError):
                self._feedback.value = self._strings["handoff_failed"]
        finally:
            self._set_busy(None)

    def _candidate_card(self, candidate: EditableMedicationCandidate) -> ft.Container:
        strings = self._strings
        fields = {
            key: ft.TextField(label=strings[key], value=getattr(candidate, key) or "", text_size=18)
            for key in ("name", "strength", "formulation", "dose_instruction", "start_date", "end_date")
        }
        times = ft.TextField(label=strings["times"], value=", ".join(candidate.local_times), text_size=18)
        frequency = ft.Dropdown(
            label=strings["frequency"],
            value=candidate.frequency if candidate.frequency in DAILY_FREQUENCIES else None,
            options=[ft.DropdownOption(key, strings[key]) for key in DAILY_FREQUENCIES],
            text_size=18,
        )
        food = ft.Dropdown(
            label=strings["food_instruction"],
            value=candidate.food_instruction if candidate.food_instruction in FOOD_INSTRUCTIONS else None,
            options=[ft.DropdownOption(key, strings[key]) for key in FOOD_INSTRUCTIONS],
            text_size=18,
        )
        details = ft.Column()
        decision = ft.Text(size=18, weight=ft.FontWeight.BOLD)
        issue = ft.Text(size=17, color=DEFAULT_THEME.error_fg)

        def collect() -> None:
            wall_times = (times.value or "").strip()
            values = {key: (control.value or "").strip() for key, control in fields.items()}
            self._review.edit_candidate(
                candidate.id,
                name=values["name"],
                strength=values["strength"],
                formulation=values["formulation"],
                dose_instruction=values["dose_instruction"],
                start_date=values["start_date"],
                end_date=values["end_date"],
                local_times=[time.strip() for time in wall_times.split(",")] if wall_times else [],
                frequency=frequency.value or "",
                food_instruction=food.value or "",
            )
            decision.value = strings[candidate.decision.value]
            issues = candidate.schedule_issues() if candidate.decision == CandidateDecision.ACCEPTED else []
            issue.value = (
                strings["complete_fields"].format(fields=", ".join(strings[key] for key in issues))
                if issues else ""
            )

        self._collect_edits.append(collect)

        async def include() -> None:
            self._review.edit_candidate(candidate.id, decision=CandidateDecision.ACCEPTED)
            collect()
            self.control.update()

        async def reject() -> None:
            self._review.edit_candidate(candidate.id, decision=CandidateDecision.REJECTED)
            collect()
            self.control.update()

        async def lookup() -> None:
            if self.busy:
                return
            name, strength, form = (
                (fields[key].value or "").strip() for key in ("name", "strength", "formulation")
            )
            if not name:
                fields["name"].error = strings["name"]
                fields["name"].update()
                return
            fields["name"].error = None
            self._set_busy("lookup_pending")
            try:
                result = await asyncio.to_thread(self._medicines.search, name, strength or None, form or None)
                details.controls = [medicine_details(result, strings)]
            finally:
                self._set_busy(None)

        async def clear_lookup() -> None:
            if details.controls:
                details.controls.clear()
                details.update()

        for key in ("name", "strength", "formulation"):
            fields[key].on_change = clear_lookup

        async def use_duration() -> None:
            if candidate.duration_days is None:
                return
            start_text = (fields["start_date"].value or "").strip()
            try:
                start = date.fromisoformat(start_text)
                if start.isoformat() != start_text:
                    raise ValueError
                fields["end_date"].value = (start + timedelta(days=candidate.duration_days - 1)).isoformat()
                fields["start_date"].error = None
                collect()
            except (ValueError, OverflowError):
                fields["start_date"].error = strings["invalid_start_date"]
            self.control.update()

        controls: list[ft.Control] = [
            ft.Text(candidate.name or strings["name"], size=22, weight=ft.FontWeight.BOLD),
            ft.Text(strings["source_quotes"], size=17, weight=ft.FontWeight.BOLD),
            *[ft.Text(quote, size=18, selectable=True) for quote in candidate.source_quotes],
        ]
        if not candidate.source_quotes:
            controls.append(ft.Text(strings["no_quote"], size=17))
        if candidate.needs_review:
            controls.append(ft.Text(strings["needs_review"], size=17, weight=ft.FontWeight.BOLD))
        if candidate.missing_fields:
            missing = ", ".join(strings.get(key, key) for key in candidate.missing_fields)
            controls.append(ft.Text(f"{strings['unclear']}\n{missing}", size=17))
        if candidate.confidence is not None:
            controls.append(ft.Text(strings["confidence"].format(value=candidate.confidence), size=16))
        if candidate.frequency and candidate.frequency not in DAILY_FREQUENCIES:
            message = strings["unsupported_frequency"].format(value=candidate.frequency)
            controls.append(ft.Text(message, size=17))
        controls.extend([fields["name"], fields["strength"], fields["formulation"],
                         self._button("lookup", lookup), details, fields["dose_instruction"],
                         frequency, times, food, fields["start_date"], fields["end_date"]])
        if candidate.duration_days is not None:
            controls.extend([
                ft.Text(strings["duration"].format(days=candidate.duration_days), size=17),
                self._button("use_duration", use_duration),
            ])
        decision.value = strings[candidate.decision.value]
        controls.extend([self._button("include", include), ft.OutlinedButton(
            strings["reject"], height=DEFAULT_THEME.button_min_height_px, on_click=reject
        ), decision, issue])
        return ft.Container(
            content=ft.Column(controls=controls, spacing=10, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            padding=16,
            border_radius=16,
            bgcolor=DEFAULT_THEME.bg_card,
        )
