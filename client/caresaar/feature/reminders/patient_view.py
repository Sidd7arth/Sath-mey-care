"""Android delivery for reminders approved through the signed-in review flow."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import closing
from pathlib import Path
from sqlite3 import Error as SQLiteError

import flet as ft

from caresaar.audio.playback.player import OfflineReminderAudioManager, PlaybackOutcome
from caresaar.core.error.errors import ClientError
from caresaar.core.network.api_client import CaresaarApiClient
from caresaar.core.time.clock import ensure_iana_timezone, utc_now
from caresaar.core.ui.strings import get_strings
from caresaar.core.ui.theme import DEFAULT_THEME
from caresaar.data.local.database import LocalDatabase
from caresaar.domain.model.models import PatientProfile, ReminderEvent, ReminderStatus
from caresaar.feature.reminders.presenter import ReminderCardView, ReminderExperiencePresenter
from caresaar.scheduling.alarm.android import AndroidAlarmService, AndroidPlaybackBackend
from caresaar.scheduling.alarm.scheduler import AlarmSpec, LocalAlarmCoordinator


class AndroidPatientReminders:
    def __init__(
        self, page: ft.Page, native: AndroidAlarmService, database_path: Path,
        patient: PatientProfile, language: str, on_back: Callable[[], None],
        on_action_saved: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._page = page
        self._native = native
        self._database_path = database_path
        self._patient = patient
        self._language = language
        self._on_back = on_back
        self._on_action_saved = on_action_saved
        self._playback = AndroidPlaybackBackend(native)
        self._card: ReminderCardView | None = None
        self._due = False
        self._busy = False
        self._message: str | None = None
        self._when: str | None = None
        self._alerts_blocked = False
        self._inexact = False
        self.control = ft.Column(spacing=16, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self._render()

    def _presenter(self, db: LocalDatabase) -> ReminderExperiencePresenter:
        audio = OfflineReminderAudioManager(db, self._database_path.parent / "audio", self._playback)
        return ReminderExperiencePresenter(db, audio)

    def _read_occurrences(self) -> list[ReminderEvent]:
        with closing(LocalDatabase(self._database_path)) as db:
            LocalAlarmCoordinator.persist_for_patient(db, self._patient.id, from_utc=utc_now())
            return db.list_upcoming_events(self._patient.id)

    async def schedule(self) -> list[ReminderEvent]:
        events = await asyncio.to_thread(self._read_occurrences)
        await self._reconcile(events)
        return events

    async def _reconcile(self, events: list[ReminderEvent]) -> None:
        now = utc_now()
        for event in events:
            await self._native.reconcile(event, self._database_path, now)

    async def prefetch(self, api: CaresaarApiClient, schedule_ids: tuple[str, ...]) -> None:
        def cache_audio() -> None:
            with closing(LocalDatabase(self._database_path)) as db:
                audio = OfflineReminderAudioManager(db, self._database_path.parent / "audio")
                for schedule in db.list_active_schedules(self._patient.id):
                    if schedule.id in schedule_ids:
                        for local_time in schedule.local_times:
                            audio.prefetch_schedule_audio(
                                api, schedule_id=schedule.id, local_time=local_time, language=self._language
                            )

        try:
            await asyncio.to_thread(cache_audio)
        except (ClientError, OSError, SQLiteError, ValueError):
            # The reminder can still use the locally installed Android voice.
            return

    async def open(self, occurrence_id: str | None = None) -> None:
        if self._busy:
            return
        self._busy = True
        self._message = None
        self._update()
        try:
            events = await asyncio.to_thread(self._read_occurrences)
            try:
                await self._reconcile(events)
            except (RuntimeError, TimeoutError, ValueError):
                self._message = "reminder_registration_failed"
            events.sort(key=lambda event: AlarmSpec.from_occurrence(event).trigger_at_utc)
            event = next((item for item in events if item.id == occurrence_id), None)
            if event is None and occurrence_id is not None:
                event = await asyncio.to_thread(self._find_unconfirmed, occurrence_id)
            if event is None and occurrence_id is None and events:
                event = events[0]
            self._card, self._when, self._due = None, None, False
            self._alerts_blocked = self._inexact = False
            if event is None:
                self._message = self._message or "no_saved_reminders"
                return
            due_at = AlarmSpec.from_occurrence(event).trigger_at_utc
            self._due = due_at <= utc_now()
            self._when = due_at.astimezone(ensure_iana_timezone(self._patient.timezone)).strftime(
                "%d/%m/%Y, %H:%M"
            )
            self._card = await asyncio.to_thread(self._read_card, event.id, False)
            try:
                state = await self._native.status(event.id)
                self._alerts_blocked = state.notifications != "ready"
                self._inexact = not state.exact_access
            except (RuntimeError, TimeoutError, ValueError):
                self._message = self._message or "reminder_registration_failed"
            if self._card and self._due and await asyncio.to_thread(self._claim, event):
                self._update()
                await self._play(event.id)
        except (OSError, SQLiteError, ValueError):
            self._message = "local_data_unavailable"
        finally:
            self._busy = False
            self._update()

    def _claim(self, event: ReminderEvent) -> bool:
        with closing(LocalDatabase(self._database_path)) as db:
            return db.claim_announcement(event)

    def _find_unconfirmed(self, event_id: str) -> ReminderEvent | None:
        with closing(LocalDatabase(self._database_path)) as db:
            event = db.get_reminder_event(event_id)
        if event and event.patient_id == self._patient.id and event.status == ReminderStatus.UNCONFIRMED:
            return event
        return None

    def _read_card(self, event_id: str, play: bool) -> ReminderCardView | None:
        with closing(LocalDatabase(self._database_path)) as db:
            payload = db.get_reminder_payload(event_id)
            if not payload or not payload["is_active"] or payload["patient_id"] != self._patient.id:
                return None
            return self._presenter(db).open_due_reminder(event_id, language=self._language, autoplay=play)

    async def _play(self, event_id: str) -> None:
        try:
            card = await asyncio.to_thread(self._read_card, event_id, True)
            outcome: PlaybackOutcome | None = card.playback if card else None
            if outcome is None or not outcome.played:
                self._message = "reminder_voice_unavailable"
        except (OSError, RuntimeError, SQLiteError, TimeoutError):
            self._message = "reminder_voice_unavailable"

    async def _speak(self) -> None:
        if self._card and self._due and not self._busy:
            self._busy = True
            self._update()
            try:
                await self._play(self._card.event_id)
            finally:
                self._busy = False
                self._update()

    def _act(self, event_id: str, taken: bool) -> ReminderEvent:
        with closing(LocalDatabase(self._database_path)) as db:
            event = db.get_reminder_event(event_id)
            payload = db.get_reminder_payload(event_id)
            if (
                event is None or event.patient_id != self._patient.id or not payload
                or not payload["is_active"]
                or (event.status not in (ReminderStatus.PENDING, ReminderStatus.SNOOZED)
                    and not (taken and event.status == ReminderStatus.UNCONFIRMED))
                or AlarmSpec.from_occurrence(event).trigger_at_utc > utc_now()
            ):
                raise ValueError("Reminder is no longer available for acknowledgement.")
            presenter = self._presenter(db)
            return presenter.mark_medicine_taken(event_id) if taken else presenter.snooze(event_id)

    async def _record_action(self, taken: bool) -> None:
        if not self._card or not self._due or self._busy:
            return
        self._busy = True
        self._update()
        saved = False
        try:
            event = await asyncio.to_thread(self._act, self._card.event_id, taken)
            saved = True
            self._card, self._when, self._due = None, None, False
            self._message = "status_acknowledged" if taken else "status_snoozed"
            try:
                await self._native.reconcile(event, self._database_path, utc_now())
            except (RuntimeError, TimeoutError, ValueError):
                self._message = "reminder_registration_failed"
        except (OSError, SQLiteError, ValueError):
            self._message = "local_data_unavailable"
        finally:
            self._busy = False
            self._update()
        if saved and self._on_action_saved:
            await self._on_action_saved()

    async def _taken(self) -> None:
        await self._record_action(True)

    async def _snooze(self) -> None:
        await self._record_action(False)

    async def _refresh(self) -> None:
        await self.open()

    async def _allow_notifications(self) -> None:
        try:
            await self._native.open_settings("notificationSettings")
        except (RuntimeError, TimeoutError, ValueError):
            self._message = "reminder_registration_failed"
            self._update()

    async def _exact_settings(self) -> None:
        try:
            await self._native.open_settings("exactAlarmSettings")
        except (RuntimeError, TimeoutError, ValueError):
            self._message = "reminder_registration_failed"
            self._update()

    async def _back(self) -> None:
        if not self._busy:
            self._on_back()

    def _render(self) -> None:
        strings = get_strings(self._language)
        height = DEFAULT_THEME.button_min_height_px
        controls: list[ft.Control] = [ft.Text(strings["nav_reminder"], size=24)]
        if self._card:
            controls.extend([
                ft.Text(self._card.medicine_name, size=25, weight=ft.FontWeight.BOLD),
                ft.Text(self._card.strength_and_form, size=18),
                ft.Text(self._card.instruction_text, size=18),
                ft.Text(self._when or "", size=18),
            ])
            if self._card.verified_image_path:
                controls.append(ft.Image(src=str(self._card.verified_image_path), height=160))
            else:
                controls.append(ft.Icon(ft.Icons.MEDICATION_OUTLINED, size=48, color=DEFAULT_THEME.accent))
            if self._due:
                for key, handler in (("speak_reminder", self._speak), ("medicine_taken", self._taken)):
                    controls.append(ft.FilledButton(strings[key], on_click=handler, height=height, disabled=self._busy))
                if self._card.status != ReminderStatus.UNCONFIRMED:
                    controls.append(ft.FilledButton(strings["snooze"], on_click=self._snooze, height=height, disabled=self._busy))
        if self._alerts_blocked:
            controls.append(ft.OutlinedButton(strings["allow_reminder_notifications"], on_click=self._allow_notifications, height=height))
        if self._inexact:
            controls.append(ft.Text(strings["reminder_inexact"], size=18))
            controls.append(ft.OutlinedButton(strings["exact_alarm_settings"], on_click=self._exact_settings, height=height))
        if self._message:
            controls.append(ft.Semantics(content=ft.Text(strings[self._message], size=18), live_region=True))
        controls.extend([
            ft.OutlinedButton(strings["refresh_reminders"], on_click=self._refresh, height=height, disabled=self._busy),
            ft.OutlinedButton(strings["back"], on_click=self._back, height=height, disabled=self._busy),
        ])
        self.control.controls = controls

    def _update(self) -> None:
        self._render()
        self._page.update()
