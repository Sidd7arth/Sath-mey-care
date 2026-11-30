"""Flet review screen for a consultation with a reviewed transcript."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from sqlite3 import Error as SQLiteError
from uuid import UUID
from zoneinfo import ZoneInfo

import flet as ft

from caresaar.core.error.errors import ClientError
from caresaar.core.ui.android import THEME, body, button, heading, panel, status
from caresaar.domain.model.models import PatientProfile
from caresaar.feature.medicines.android_view import medicine_details
from caresaar.feature.medicines.presenter import MedicinesPresenter
from caresaar.feature.prescriptionreview.presenter import (
    DAILY_FREQUENCIES,
    FOOD_INSTRUCTIONS,
    CandidateDecision,
    EditableMedicationCandidate,
    PrescriptionReviewPresenter,
    parse_review_date,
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
        self._locale = ft.Locale(language, "IN")
        self._on_schedules_saved = on_schedules_saved
        self._collect_edits: list[Callable[[], None]] = []
        self.busy = False
        self._form = ft.Column(spacing=18, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self._feedback = ft.Text(size=18, color=THEME.error_fg)
        self._feedback_notice = ft.Semantics(
            content=ft.Container(
                content=self._feedback, bgcolor=THEME.error_bg, border_radius=10, padding=12,
            ),
            live_region=True,
            visible=False,
        )
        self._progress = ft.Text(size=18, color=THEME.fg_primary, visible=False)
        self._back = button(self._strings["back"], on_back)
        self.control = ft.Column(
            controls=[
                self._back,
                heading(self._strings["title"]),
                body(self._strings["review_intro"], muted=True),
                self._form,
                ft.Semantics(content=self._progress, live_region=True),
                self._feedback_notice,
            ],
            spacing=16,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self._render_form()

    def _render_form(self) -> None:
        state = self._review.state
        strings = self._strings
        self._collect_edits.clear()
        if state.is_confirmed:
            self._form.controls = [status(strings["already_approved"])]
        elif not state.prescription_id:
            self._form.controls = [button(strings["extract"], self._extract, primary=True)]
        elif not state.candidates:
            self._form.controls = [status(strings["no_medicines"])]
        else:
            self._form.controls = [
                self._candidate_card(candidate) for candidate in state.candidates
            ]
            self._form.controls.append(panel([
                heading(strings["approval_heading"], level=2),
                body(strings["timezone"].format(timezone=self._patient.timezone), muted=True),
                button(strings["approve"], self._approve, primary=True),
            ]))

    def _set_busy(self, label: str | None) -> None:
        self.busy = label is not None
        self._form.disabled = self.busy
        self._back.disabled = self.busy
        self._progress.visible = self.busy
        self._progress.value = self._strings[label] if label else ""
        self._feedback_notice.visible = bool(self._feedback.value)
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
                    self._form.controls = [button(self._strings["retry_save"], self._approve, primary=True)]
                    self._collect_edits.clear()
                self._show_review_error()
                return

            self._form.controls = [status(self._strings["saved"])]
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
        for key in ("start_date", "end_date"):
            fields[key].hint_text = "YYYY-MM-DD"
        times = ft.TextField(
            label=strings["times"], value=", ".join(candidate.local_times),
            text_size=18,
        )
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
        details = ft.Column(visible=False)
        decision = ft.Text(size=18, weight=ft.FontWeight.W_600, color=THEME.accent)
        issue = ft.Text(size=18, color=THEME.error_fg, visible=False)
        summary = body("", muted=True)
        summary.visible = False
        editor = ft.Column(spacing=16, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        title = heading(candidate.name or strings["name"], level=2)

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
            expected_count = DAILY_FREQUENCIES.get(candidate.frequency or "")
            errors = {
                key: strings[reason].format(count=expected_count)
                for key, reason in candidate.schedule_field_errors().items()
            }
            validating = candidate.decision == CandidateDecision.ACCEPTED
            issue.visible = validating and bool(errors)
            issue.value = (
                strings["complete_fields"].format(fields=", ".join(strings[key] for key in errors))
                if issue.visible else ""
            )
            for key, field in fields.items():
                # Lookup and duration can flag a single field before the medicine is included.
                flagged = candidate.decision == CandidateDecision.PENDING and field.error is not None
                field.error = errors.get(key) if validating or flagged else None
            frequency.error_text = errors.get("frequency") if validating else None
            food.error_text = errors.get("food_instruction") if validating else None
            times.error = errors.get("times") if validating else None
            if self._feedback.value:
                self._show_review_error()
                self._feedback_notice.visible = bool(self._feedback.value)
            summary.visible = not editor.visible and candidate.decision == CandidateDecision.ACCEPTED
            if summary.visible:
                summary.value = strings["schedule_summary"].format(
                    dose=candidate.dose_instruction,
                    times=", ".join(candidate.local_times),
                    start=candidate.start_date,
                    end=candidate.end_date,
                )
            if not editor.visible and isinstance(title.content, ft.Text):
                title.content.value = candidate.name or strings["name"]

        self._collect_edits.append(collect)

        async def include() -> None:
            self._review.edit_candidate(candidate.id, decision=CandidateDecision.ACCEPTED)
            collect()
            if not issue.visible:
                editor.visible = False
                edit.visible = True
                collect()
            self.control.update()

        async def reject() -> None:
            self._review.edit_candidate(candidate.id, decision=CandidateDecision.REJECTED)
            editor.visible = False
            edit.visible = True
            collect()
            self.control.update()

        async def reopen() -> None:
            editor.visible = True
            edit.visible = False
            collect()
            self.control.update()

        edit = button(strings["edit_medicine"], reopen)
        edit.visible = False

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
                details.visible = True
            finally:
                self._set_busy(None)

        async def field_changed(event: ft.Event) -> None:
            if self.busy:
                return
            if any(event.control is fields[key] for key in ("name", "strength", "formulation")):
                details.controls.clear()
                details.visible = False
            collect()
            self.control.update()

        for field in (*fields.values(), times):
            field.on_change = field_changed
        frequency.on_select = field_changed
        food.on_select = field_changed

        async def use_duration() -> None:
            if candidate.duration_days is None:
                return
            start_text = (fields["start_date"].value or "").strip()
            try:
                start = parse_review_date(start_text)
                if start is None:
                    raise ValueError
                fields["end_date"].value = (start + timedelta(days=candidate.duration_days - 1)).isoformat()
                fields["start_date"].error = None
                collect()
            except (ValueError, OverflowError):
                fields["start_date"].error = strings["invalid_start_date"]
            self.control.update()

        async def pick_date(key: str, label: str) -> None:
            field = fields[key]
            current = (field.value or "").strip()
            selected = parse_review_date(current)
            today = datetime.now(ZoneInfo(self._patient.timezone)).date()
            picker = ft.DatePicker(
                value=selected,
                first_date=min(date(1900, 1, 1), selected or today),
                last_date=max(date(2100, 12, 31), selected or today),
                current_date=today,
                locale=self._locale,
                help_text=strings[label], cancel_text=strings["cancel"], confirm_text=strings["use_date"],
            )

            async def date_selected() -> None:
                value = picker.value
                if value is not None:
                    field.value = (value.date() if isinstance(value, datetime) else value).isoformat()
                    field.error = None
                    collect()
                    self.control.update()

            picker.on_change = date_selected
            self.control.page.show_dialog(picker)

        async def pick_start_date() -> None:
            await pick_date("start_date", "pick_start_date")

        async def pick_end_date() -> None:
            await pick_date("end_date", "pick_end_date")

        async def add_time() -> None:
            picker = ft.TimePicker(
                locale=self._locale, hour_format=ft.TimePickerHourFormat.H24,
                help_text=strings["add_time"], cancel_text=strings["cancel"], confirm_text=strings["use_time"],
            )

            async def time_selected() -> None:
                if picker.value is None:
                    return
                selected = picker.value.strftime("%H:%M")
                existing = [value.strip() for value in (times.value or "").split(",") if value.strip()]
                times.value = ", ".join(dict.fromkeys([*existing, selected]))
                collect()
                self.control.update()

            picker.on_change = time_selected
            self.control.page.show_dialog(picker)

        source: list[ft.Control] = [
            heading(strings["source_quotes"], level=3),
            *[ft.Text(quote, size=18, selectable=True) for quote in candidate.source_quotes],
        ]
        if not candidate.source_quotes:
            source.append(body(strings["no_quote"]))
        if candidate.confidence is not None:
            source.append(body(strings["confidence"].format(value=candidate.confidence), muted=True))
        editor.controls.append(ft.Container(
            content=ft.Column(source, spacing=8), bgcolor=THEME.bg_sidebar, padding=14, border_radius=10,
        ))
        if candidate.needs_review:
            message = strings["needs_review"]
            if candidate.missing_fields:
                missing = ", ".join(strings.get(key, key) for key in candidate.missing_fields)
                message = f"{message}\n{strings['unclear']}\n{missing}"
            editor.controls.append(ft.Container(
                content=ft.Text(message, size=18, color=THEME.warning_fg),
                bgcolor=THEME.warning_bg, border_radius=10, padding=12,
            ))
        editor.controls.extend([
            heading(strings["medicine_fields"], level=3),
            fields["name"], fields["strength"], fields["formulation"], fields["dose_instruction"], food,
            button(strings["lookup"], lookup), details,
            ft.Divider(), heading(strings["reminder_fields"], level=3),
        ])
        if candidate.frequency and candidate.frequency not in DAILY_FREQUENCIES:
            editor.controls.append(body(strings["unsupported_frequency"].format(value=candidate.frequency)))
        editor.controls.extend([
            frequency, times, body(strings["time_format"], muted=True), button(strings["add_time"], add_time),
            fields["start_date"], button(strings["pick_start_date"], pick_start_date),
            fields["end_date"], button(strings["pick_end_date"], pick_end_date),
        ])
        if candidate.duration_days is not None:
            editor.controls.extend([
                body(strings["duration"].format(days=candidate.duration_days), muted=True),
                button(strings["use_duration"], use_duration),
            ])
        decision.value = strings[candidate.decision.value]
        editor.controls.extend([
            ft.Semantics(content=issue, live_region=True),
            button(strings["include"], include, primary=True),
            button(strings["reject"], reject),
        ])
        return panel([title, ft.Semantics(content=decision, live_region=True), summary, editor, edit])
