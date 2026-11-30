"""Accessible Android home and patient setup screens."""

from __future__ import annotations

import asyncio
import json
import os
from hashlib import sha256
from pathlib import Path
from sqlite3 import Error as SQLiteError
from uuid import UUID

import flet as ft
from flet_audio_recorder import AudioRecorder  # type: ignore[import-untyped]
from flet_secure_storage import SecureStorage  # type: ignore[import-untyped]

from caresaar.audio.recording.android_recorder import AndroidWavRecorder
from caresaar.core.error.errors import ClientError, ErrorKind
from caresaar.core.network.api_client import CaresaarApiClient, RemoteTranscript
from caresaar.core.ui.strings import get_strings
from caresaar.core.ui.theme import DEFAULT_THEME
from caresaar.data.local.database import LocalDatabase
from caresaar.feature.home.presenter import HomePresenter, HomeSummary
from caresaar.feature.medicines.presenter import MedicinesPresenter
from caresaar.feature.onboarding.presenter import PatientSetupPresenter, load_backend_origin
from caresaar.feature.prescriptionreview.android_view import (
    REVIEW_ROUTE_PREFIX,
    PrescriptionReviewView,
    SchedulesSaved,
    prescription_review_route,
)
from caresaar.feature.prescriptionreview.presenter import PrescriptionReviewPresenter
from caresaar.feature.recording.android_view import AndroidConsultationView
from caresaar.feature.reminders.patient_view import AndroidPatientReminders
from caresaar.feature.transcript.android_history import AndroidTranscriptHistory
from caresaar.scheduling.alarm.android import AndroidAlarmService


async def show_home(page: ft.Page, *, on_schedules_saved: SchedulesSaved | None = None) -> None:
    theme = DEFAULT_THEME
    page.theme_mode = ft.ThemeMode.LIGHT
    page.theme = ft.Theme(color_scheme_seed=theme.accent)
    page.bgcolor = theme.bg_primary
    page.padding = 0

    origin = load_backend_origin()
    directory = os.getenv("FLET_APP_STORAGE_DATA")
    api = CaresaarApiClient(origin, timeout_seconds=45) if origin and directory else None
    setup = PatientSetupPresenter(api, Path(directory)) if api and directory else None
    recorder_service = AudioRecorder()
    secure_storage = SecureStorage()
    session_key = f"caresaar-refresh-{sha256(origin.encode()).hexdigest()}" if origin else None
    alert_status: str | None = None
    language = "en"
    summary: HomeSummary | None = None
    setting_up = False
    creating_account = False
    busy = False
    restoring_session = False
    retry_restore = False
    feedback: str | None = None
    notice: str | None = None
    consultation: AndroidConsultationView | None = None
    history: AndroidTranscriptHistory | None = None
    review_db: LocalDatabase | None = None
    review_view: PrescriptionReviewView | None = None
    review_id: str | None = None
    native_alarms: AndroidAlarmService | None = None
    reminders: AndroidPatientReminders | None = None
    offline_database: Path | None = None
    content = ft.Column(
        spacing=20,
        scroll=ft.ScrollMode.AUTO,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )
    email = ft.TextField(keyboard_type=ft.KeyboardType.EMAIL, max_length=254)
    password = ft.TextField(password=True, can_reveal_password=True, max_length=256)
    confirm_password = ft.TextField(password=True, can_reveal_password=True, max_length=256)
    name = ft.TextField(max_length=120, capitalization=ft.TextCapitalization.WORDS)

    def render() -> None:
        if reminders is not None:
            content.controls = [reminders.control]
            page.update()
            return
        if review_view is not None:
            content.controls = [review_view.control]
            page.update()
            return
        if consultation is not None:
            content.controls = [consultation.control]
            page.update()
            return
        if history is not None:
            content.controls = [history.control]
            page.update()
            return
        strings = get_strings(language)
        title = strings["app_title"]
        page.title = title
        content.controls = [
            ft.Text(title, size=28, weight=ft.FontWeight.BOLD, color=theme.fg_primary),
            ft.OutlinedButton(
                "हिन्दी" if language == "en" else "English",
                height=theme.button_min_height_px,
                disabled=busy,
                on_click=change_language,
            ),
        ]
        if restoring_session:
            content.controls.append(ft.Text(strings["restoring_sign_in"], size=18))
            page.update()
            return
        signed_in = bool(setup and setup.signed_in)
        if setting_up:
            if setup is None:
                message = "local_data_unavailable" if origin else "sign_in_unavailable"
                content.controls.append(ft.Text(strings[message], size=18, color=theme.error_fg))
            else:
                account_action = "create_account" if creating_account else "sign_in"
                heading = "set_up_profile" if signed_in else account_action
                content.controls.append(ft.Text(strings[heading], size=22, weight=ft.FontWeight.BOLD))
                email.label = strings["email_label"]
                password.label = strings["password_label"]
                confirm_password.label = strings["confirm_password"]
                name.label = strings["patient_name_label"]
                for field in (email, password, confirm_password, name):
                    field.disabled = busy
                content.controls.extend([name] if signed_in else [email, password])
                if creating_account and not signed_in:
                    content.controls.append(confirm_password)
                submit_label = "save_profile" if signed_in else account_action
                content.controls.append(
                    ft.FilledButton(
                        strings["working"] if busy else strings[submit_label],
                        height=theme.button_min_height_px,
                        disabled=busy,
                        on_click=submit,
                    )
                )
                if not signed_in:
                    switch_label = "back_to_sign_in" if creating_account else "create_account"
                    content.controls.append(
                        ft.OutlinedButton(
                            strings[switch_label],
                            height=theme.button_min_height_px,
                            disabled=busy,
                            on_click=switch_account_mode,
                        )
                    )
        else:
            profile = summary.patient if summary else None
            details: list[ft.Control] = [
                ft.Text(strings["nav_home"], size=22, weight=ft.FontWeight.BOLD),
                ft.Text(profile.display_name if profile else strings["no_local_profile"], size=18),
            ]
            if summary is not None:
                schedule_count = summary.active_schedule_count
                details.append(
                    ft.Text(
                        strings["local_schedule_count"].format(count=schedule_count)
                        if schedule_count
                        else strings["no_approved_schedules"],
                        size=18,
                        color=theme.fg_muted,
                    )
                )
            if signed_in and profile:
                details.append(ft.OutlinedButton(
                    "Sync caregiver alerts" if language == "en" else "देखभालकर्ता अलर्ट जाँचें",
                    on_click=sync_alerts, disabled=busy, height=theme.button_min_height_px,
                ))
                if alert_status:
                    details.append(ft.Text(alert_status, size=20))
            content.controls.append(
                ft.Container(
                    content=ft.Column(controls=details, spacing=12),
                    padding=20,
                    bgcolor=theme.bg_card,
                    border_radius=16,
                )
            )
            if not signed_in:
                if retry_restore:
                    content.controls.append(ft.FilledButton(
                        strings["retry_saved_sign_in"], height=theme.button_min_height_px,
                        on_click=restore_sign_in,
                    ))
                content.controls.append(
                    ft.FilledButton(
                        strings["set_up_profile"],
                        height=theme.button_min_height_px,
                        on_click=open_setup,
                    )
                )
            elif profile is not None:
                content.controls.extend([
                    ft.FilledButton(
                        strings["nav_recording"],
                        height=theme.button_min_height_px,
                        on_click=open_consultation,
                    ),
                    ft.OutlinedButton(
                        strings["saved_transcripts"],
                        height=theme.button_min_height_px,
                        on_click=open_history,
                    ),
                ])
            if profile is not None and native_alarms is not None:
                content.controls.append(ft.OutlinedButton(
                    strings["nav_reminder"], height=theme.button_min_height_px, on_click=open_reminders,
                ))
        if notice:
            content.controls.append(
                ft.Semantics(content=ft.Text(strings[notice], size=18), live_region=True)
            )
        if feedback:
            content.controls.append(
                ft.Semantics(
                    content=ft.Text(strings[feedback], size=18, color=theme.error_fg),
                    live_region=True,
                )
            )
        if signed_in or offline_database is not None or setting_up:
            content.controls.append(
                ft.OutlinedButton(
                    strings["sign_out" if signed_in or offline_database is not None else "back"],
                    height=theme.button_min_height_px,
                    disabled=busy,
                    on_click=back_or_sign_out,
                )
            )
        page.update()

    async def sync_alerts() -> None:
        nonlocal busy, alert_status
        if busy or not setup or not setup.signed_in:
            return
        busy = True
        render()
        try:
            alert_status = await asyncio.to_thread(setup.sync_caregiver_alerts)
        except (ClientError, ValueError, OSError, SQLiteError):
            alert_status = "Caregiver status unavailable. Check the connection and sign-in."
        finally:
            busy = False
            render()

    async def change_language() -> None:
        nonlocal language
        if not busy:
            language = "hi" if language == "en" else "en"
            render()

    async def open_setup() -> None:
        nonlocal setting_up
        setting_up = True
        render()

    async def remember_sign_in() -> bool:
        if setup is None or session_key is None or not setup.refresh_token or setup.user_id is None:
            return False
        try:
            await secure_storage.set(session_key, json.dumps({
                "refresh_token": setup.refresh_token, "user_id": str(setup.user_id),
            }))
        except (RuntimeError, TimeoutError, ValueError):
            return False
        return True

    async def remove_saved_sign_in() -> bool:
        if session_key is None:
            return True
        try:
            await secure_storage.remove(session_key)
        except (RuntimeError, TimeoutError, ValueError):
            return False
        return True

    async def restore_sign_in() -> None:
        nonlocal busy, restoring_session, retry_restore, feedback, notice, setting_up, summary, language
        nonlocal offline_database
        if setup is None or session_key is None or busy:
            return
        busy = restoring_session = True
        retry_restore = False
        render()
        cached_user_id = None
        try:
            refresh_token = await secure_storage.get(session_key)
            if not isinstance(refresh_token, str) or not refresh_token:
                return
            if refresh_token.startswith("{"):
                record = json.loads(refresh_token)
                cached_user_id = UUID(record["user_id"])
                refresh_token = record["refresh_token"]
            if not isinstance(refresh_token, str) or not refresh_token:
                return
            await asyncio.to_thread(setup.restore_session, refresh_token)
            notice = None if await remember_sign_in() else "session_storage_unavailable"
            cached_user_id = setup.user_id
            summary = await asyncio.to_thread(setup.load_primary_profile)
            offline_database = None
            setting_up = summary is None or summary.patient is None
            if summary is not None and summary.patient is not None:
                language = summary.patient.preferred_language
            feedback = None
        except ClientError as exc:
            setup.sign_out()
            summary = None
            offline_database = None
            if exc.kind == ErrorKind.UNAUTHORIZED:
                setting_up = True
                feedback = "sign_in_again"
                if not await remove_saved_sign_in():
                    notice = "session_storage_unavailable"
            else:
                setting_up = False
                retry_restore = True
                feedback = "restore_sign_in_failed"
                if cached_user_id is not None:
                    try:
                        cached = await asyncio.to_thread(setup.load_cached_profile, cached_user_id)
                    except (OSError, SQLiteError):
                        cached = None
                    if cached is not None:
                        offline_database, summary = cached
                        if summary.patient is not None:
                            language = summary.patient.preferred_language
        except (RuntimeError, TimeoutError, ValueError, TypeError, KeyError):
            notice = "session_storage_unavailable"
        finally:
            busy = restoring_session = False
            render()

    def close_consultation() -> None:
        nonlocal consultation
        consultation = None
        render()

    async def expire_session() -> None:
        nonlocal consultation, history, summary, setting_up, feedback
        if setup is not None:
            setup.sign_out()
        consultation = None
        history = None
        summary = None
        setting_up = True
        feedback = "sign_in_again"
        await restore_sign_in()

    def show_consultation(saved_transcript: RemoteTranscript | None = None) -> None:
        nonlocal consultation
        if api is None or setup is None or summary is None or summary.patient is None:
            return
        account_dir = setup.account_data_dir
        if account_dir is None:
            return
        temporary_directory = os.getenv("FLET_APP_STORAGE_TEMP")
        recording_dir = (
            Path(temporary_directory) / "consultations" / account_dir.name
            if temporary_directory else account_dir / "recordings"
        )
        consultation = AndroidConsultationView(
            page=page,
            api=api,
            recorder=AndroidWavRecorder(recorder_service, recording_dir),
            patient_id=summary.patient.id,
            language=language,
            on_back=close_consultation,
            on_session_expired=expire_session,
            on_transcript_reviewed=open_review,
            saved_transcript=saved_transcript,
        )
        render()

    async def open_consultation() -> None:
        show_consultation()

    def close_history() -> None:
        nonlocal history
        history = None
        render()

    async def open_history() -> None:
        nonlocal history
        if api is None or summary is None or summary.patient is None or history is not None:
            return
        history = AndroidTranscriptHistory(
            page, api, summary.patient, language, show_consultation, close_history, expire_session
        )
        render()
        await history.load()

    async def schedules_saved(ids: tuple[str, ...]) -> None:
        nonlocal summary
        try:
            view = make_reminder_view()
            if view is not None and api is not None:
                await view.schedule()
                asyncio.create_task(view.prefetch(api, ids))
            if on_schedules_saved is not None:
                await on_schedules_saved(ids)
        finally:
            if review_db is not None:
                summary = await asyncio.to_thread(HomePresenter(review_db).load_summary)

    def apply_route(route: str) -> None:
        nonlocal review_db, review_view, review_id, feedback
        if review_view is not None and review_view.busy:
            return
        consultation_id = None
        if isinstance(route, str) and route.startswith(REVIEW_ROUTE_PREFIX):
            try:
                consultation_id = str(UUID(route.removeprefix(REVIEW_ROUTE_PREFIX)))
            except ValueError:
                return
        if review_view is not None and consultation_id == review_id:
            return
        if review_db is not None:
            review_db.close()
            review_db = None
        review_view = None
        review_id = None
        patient = summary.patient if summary else None
        if consultation_id and setup and setup.signed_in and api and patient:
            try:
                review_db = setup.open_local_database()
            except (OSError, SQLiteError, ClientError):
                feedback = "local_data_unavailable"
            else:
                review_id = consultation_id
                review_view = PrescriptionReviewView(
                    consultation_id, patient, language,
                    PrescriptionReviewPresenter(api, review_db), MedicinesPresenter(api),
                    review_back, schedules_saved,
                )
        render()

    async def review_back() -> None:
        apply_route("/")
        await page.push_route("/")

    async def open_review(consultation_id: str) -> None:
        route = prescription_review_route(consultation_id)
        apply_route(route)
        await page.push_route(route)

    async def route_changed(event: ft.RouteChangeEvent) -> None:
        apply_route(event.route)

    def close_reminders() -> None:
        nonlocal reminders
        reminders = None
        render()

    def make_reminder_view() -> AndroidPatientReminders | None:
        account_dir = setup.account_data_dir if setup else None
        database = account_dir / "caresaar_local.db" if account_dir else offline_database
        if native_alarms is None or database is None or summary is None or summary.patient is None:
            return None
        return AndroidPatientReminders(page, native_alarms, database, summary.patient, language, close_reminders)

    async def show_reminders(occurrence_id: str | None = None) -> None:
        nonlocal reminders
        if reminders is None:
            reminders = make_reminder_view()
        if reminders is not None:
            render()
            await reminders.open(occurrence_id)

    async def open_reminders() -> None:
        await show_reminders()

    async def notification_tap(_event: ft.ControlEvent | None = None) -> None:
        if native_alarms is None or summary is None or busy or consultation or review_view or history:
            return
        try:
            occurrence_id = await native_alarms.take_notification_tap()
        except (RuntimeError, TimeoutError, ValueError):
            return
        if occurrence_id:
            await show_reminders(occurrence_id)

    async def on_lifecycle(event: ft.AppLifecycleStateChangeEvent) -> None:
        if consultation is not None:
            await consultation.on_lifecycle(event)
        elif event.state == ft.AppLifecycleState.RESUME:
            await notification_tap()

    async def switch_account_mode() -> None:
        nonlocal creating_account, feedback, notice
        if busy:
            return
        creating_account = not creating_account
        password.value = ""
        confirm_password.value = ""
        feedback = None
        notice = None
        render()

    async def submit() -> None:
        nonlocal busy, creating_account, feedback, language, notice, retry_restore, setting_up, summary
        nonlocal offline_database
        if busy or setup is None:
            return
        authenticating = not setup.signed_in
        signing_up = authenticating and creating_account
        email_value = (email.value or "").strip()
        password_value = password.value or ""
        name_value = (name.value or "").strip()
        if authenticating and ("@" not in email_value or not password_value):
            feedback = "enter_sign_in_details"
            render()
            return
        if signing_up and password_value != (confirm_password.value or ""):
            feedback = "passwords_do_not_match"
            render()
            return
        if not authenticating and not name_value:
            feedback = "enter_patient_name"
            render()
            return

        password.value = ""
        confirm_password.value = ""
        busy = True
        feedback = None
        notice = None
        render()
        try:
            if signing_up:
                summary = await asyncio.to_thread(setup.sign_up, email_value, password_value)
                creating_account = False
                if not setup.signed_in:
                    notice = "confirm_account_email"
            elif authenticating:
                summary = await asyncio.to_thread(setup.sign_in, email_value, password_value)
            else:
                summary = await asyncio.to_thread(setup.set_up_profile, name_value, language)
            if authenticating and setup.signed_in:
                offline_database = None
                retry_restore = False
                if not await remember_sign_in():
                    notice = "session_storage_unavailable"
            if summary is not None and summary.patient is not None:
                language = summary.patient.preferred_language
                setting_up = False
        except ClientError as exc:
            feedback = "sign_up_failed" if signing_up else "profile_request_failed"
            if exc.kind == ErrorKind.NETWORK_UNAVAILABLE:
                feedback = "profile_network_unavailable"
            elif exc.kind == ErrorKind.UNAUTHORIZED:
                if not signing_up:
                    feedback = "sign_in_rejected" if authenticating else "sign_in_again"
                setup.sign_out()
                summary = None
        finally:
            busy = False
            render()

    async def back_or_sign_out() -> None:
        nonlocal busy, setting_up, creating_account, feedback, notice, retry_restore, summary, alert_status
        nonlocal offline_database
        if busy:
            return
        if setup is not None and (setup.signed_in or offline_database is not None):
            busy = True
            render()
            cleared = await remove_saved_sign_in()
            busy = False
            if not cleared:
                feedback = "secure_sign_out_failed"
                render()
                return
            setup.sign_out()
            offline_database = None
            retry_restore = False
        email.value = ""
        password.value = ""
        confirm_password.value = ""
        name.value = ""
        setting_up = False
        creating_account = False
        feedback = None
        notice = None
        summary = None
        alert_status = None
        render()

    page.on_app_lifecycle_state_change = on_lifecycle
    page.on_route_change = route_changed
    if page.platform == ft.PagePlatform.ANDROID and not page.web:
        native_alarms = AndroidAlarmService(on_notification_tap=notification_tap)
    page.add(ft.SafeArea(content, expand=True, minimum_padding=24))
    render()
    await restore_sign_in()
    apply_route(page.route)
    await notification_tap()
