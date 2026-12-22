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
from caresaar.core.ui.android import THEME, android_theme, body, button, heading, panel, status
from caresaar.core.ui.strings import get_strings
from caresaar.data.local.database import LocalDatabase
from caresaar.feature.caregiver.android_view import AndroidCaregiverSettings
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
    page.theme_mode = ft.ThemeMode.LIGHT
    page.theme = android_theme()
    page.bgcolor = THEME.bg_primary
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
    caregiver: AndroidCaregiverSettings | None = None
    offline_database: Path | None = None
    sync_lock = asyncio.Lock()
    content = ft.Column(
        spacing=22,
        scroll=ft.ScrollMode.AUTO,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )
    email = ft.TextField(
        keyboard_type=ft.KeyboardType.EMAIL, max_length=254,
        autocorrect=False, enable_suggestions=False,
    )
    password = ft.TextField(password=True, can_reveal_password=True, max_length=256)
    confirm_password = ft.TextField(password=True, can_reveal_password=True, max_length=256)
    name = ft.TextField(max_length=120, capitalization=ft.TextCapitalization.WORDS)

    def render() -> None:
        strings = get_strings(language)
        page.title = strings["app_title"]
        page.locale_configuration = ft.LocaleConfiguration(
            supported_locales=[ft.Locale("en", "IN"), ft.Locale("hi", "IN")],
            current_locale=ft.Locale(language, "IN"),
        )
        for view in (reminders, review_view, consultation, history, caregiver):
            if view is not None:
                content.controls = [view.control]
                page.update()
                return

        content.controls = [
            ft.Row(
                [
                    ft.Text(strings["app_name"], size=22, weight=ft.FontWeight.W_600,
                            color=THEME.accent, expand=True),
                    button("हिन्दी" if language == "en" else "English", change_language, disabled=busy),
                ],
                spacing=12,
            )
        ]
        if restoring_session:
            content.controls.append(status(strings["restoring_sign_in"]))
            page.update()
            return
        signed_in = bool(setup and setup.signed_in)
        if setting_up:
            account_action = "create_account" if creating_account else "sign_in"
            screen_title = "set_up_profile" if signed_in else account_action
            content.controls.append(heading(strings[screen_title]))
            if setup is None:
                message = "local_data_unavailable" if origin else "sign_in_unavailable"
                content.controls.append(status(strings[message], error=True))
            else:
                email.label = strings["email_label"]
                password.label = strings["password_label"]
                confirm_password.label = strings["confirm_password"]
                name.label = strings["patient_name_label"]
                for field in (email, password, confirm_password, name):
                    field.disabled = busy
                form: list[ft.Control] = [name] if signed_in else [email, password]
                if creating_account and not signed_in:
                    form.append(confirm_password)
                if notice:
                    form.insert(0, status(strings[notice]))
                if feedback:
                    form.append(status(strings[feedback], error=True))
                submit_label = "save_profile" if signed_in else account_action
                if busy:
                    form.append(status(strings["working"]))
                form.append(button(strings[submit_label], submit, primary=True, disabled=busy))
                content.controls.append(panel(form))
                if not signed_in:
                    switch_label = "back_to_sign_in" if creating_account else "create_account"
                    content.controls.append(button(strings[switch_label], switch_account_mode, disabled=busy))
        else:
            profile = summary.patient if summary else None
            content.controls.append(heading(strings["care_routine"]))
            if profile and summary:
                count = summary.active_schedule_count
                schedule_message = (
                    strings["local_schedule_count"].format(count=count)
                    if count else strings["no_approved_schedules"]
                )
                content.controls.extend([
                    body(profile.display_name),
                    panel([heading(strings["medicine_schedules"], level=2), body(schedule_message)]),
                ])
                if signed_in:
                    content.controls.extend([
                        button(strings["nav_recording"], open_consultation, primary=True, disabled=busy),
                        button(strings["saved_transcripts"], open_history, disabled=busy),
                    ])
                if native_alarms is not None:
                    content.controls.append(button(strings["nav_reminder"], open_reminders, disabled=busy))
                if signed_in:
                    content.controls.append(button(strings["caregiver_settings"], open_caregiver, disabled=busy))
                    content.controls.append(button(strings["sync_caregiver_alerts"], sync_alerts, disabled=busy))
                    if alert_status:
                        content.controls.append(status(alert_status))
            if not signed_in or profile is None:
                actions: list[ft.Control] = []
                if profile is None:
                    actions.append(body(strings["no_local_profile"]))
                if retry_restore:
                    actions.append(button(strings["retry_saved_sign_in"], restore_sign_in, disabled=busy))
                label = "set_up_profile" if signed_in else "sign_in"
                actions.append(button(strings[label], open_setup, primary=True, disabled=busy))
                content.controls.append(panel(actions))
            if notice:
                content.controls.append(status(strings[notice]))
            if feedback:
                content.controls.append(status(strings[feedback], error=True))
        if signed_in or offline_database is not None or setting_up:
            label = "sign_out" if signed_in or offline_database is not None else "back"
            content.controls.append(button(strings[label], back_or_sign_out, disabled=busy))
        page.update()

    async def close_caregiver() -> None:
        nonlocal caregiver
        caregiver = None
        render()
        await notification_tap()

    async def open_caregiver() -> None:
        nonlocal caregiver
        if api is None or not setup or not setup.signed_in or not summary or not summary.patient:
            return
        caregiver = AndroidCaregiverSettings(page, api, summary.patient.id, language, close_caregiver)
        render()
        await caregiver.load()

    async def sync_alerts() -> None:
        nonlocal busy, alert_status
        if busy or not setup or not setup.signed_in:
            return
        busy = True
        render()
        try:
            async with sync_lock:
                alert_status = await asyncio.to_thread(setup.sync_caregiver_alerts)
        except (ClientError, ValueError, OSError, SQLiteError):
            alert_status = "Caregiver status unavailable. Check the connection and sign-in."
        finally:
            busy = False
            render()

    async def refresh_local_routine() -> None:
        """Reconcile the next alarms and retry queued writes when foregrounded."""
        view = make_reminder_view()
        if view is not None:
            try:
                await view.schedule()
            except (OSError, RuntimeError, TimeoutError, TypeError, SQLiteError, ValueError):
                # The reminders screen has permission and registration diagnostics.
                pass
        await sync_saved_actions()

    async def sync_saved_actions() -> None:
        async with sync_lock:
            if setup is not None and setup.signed_in and summary and summary.patient:
                try:
                    await asyncio.to_thread(setup.sync_pending_actions)
                except (OSError, SQLiteError, ClientError):
                    pass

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
        return AndroidPatientReminders(
            page, native_alarms, database, summary.patient, language, close_reminders, sync_saved_actions,
        )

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
        if native_alarms is None or summary is None or busy or consultation or review_view or history or caregiver:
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
            await refresh_local_routine()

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
            apply_route(page.route)
        await refresh_local_routine()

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

    name.on_submit = submit
    confirm_password.on_submit = submit
    page.on_app_lifecycle_state_change = on_lifecycle
    page.on_route_change = route_changed
    if page.platform == ft.PagePlatform.ANDROID and not page.web:
        native_alarms = AndroidAlarmService(on_notification_tap=notification_tap)
    page.add(ft.SafeArea(
        ft.Container(
            content=ft.Container(content=content, width=600),
            alignment=ft.Alignment.TOP_CENTER,
            expand=True,
        ),
        expand=True,
        minimum_padding=ft.Padding(left=18, top=16, right=18, bottom=24),
    ))
    render()
    await restore_sign_in()
    apply_route(page.route)
    await notification_tap()
    await refresh_local_routine()
