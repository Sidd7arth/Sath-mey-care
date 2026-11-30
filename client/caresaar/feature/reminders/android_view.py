"""Development-only approval, permission, and offline reminder screens."""

from __future__ import annotations

import asyncio
import os
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import flet as ft

from caresaar.core.error.errors import ClientError, ErrorKind
from caresaar.core.network.api_client import CaresaarApiClient
from caresaar.core.time.clock import DEFAULT_TIMEZONE, ensure_iana_timezone, utc_now
from caresaar.domain.model.models import ReminderStatus
from caresaar.feature.onboarding.presenter import load_backend_origin
from caresaar.feature.reminders.demo import (
    INSTRUCTIONS,
    MEDICINE_NAME,
    DemoReminder,
    draft_due_time,
)
from caresaar.feature.reminders.presenter import ReminderCardView
from caresaar.scheduling.alarm.android import (
    AndroidAlarmService,
    AndroidAlarmStatus,
    AndroidPlaybackBackend,
)
from caresaar.scheduling.alarm.scheduler import AlarmSpec
from caresaar.scheduling.state.state_machine import EscalationPolicy


async def show_reminder_demo(page: ft.Page) -> None:
    page.title = "Caresaar DEMO"
    page.theme_mode = ft.ThemeMode.LIGHT
    page.padding = 24
    storage = os.getenv("FLET_APP_STORAGE_DATA")
    if not storage:
        page.add(ft.Text("DEMO private storage is unavailable.", size=24))
        return
    storage_root = Path(storage)
    native: AndroidAlarmService | None = None
    playback = None
    if page.platform == ft.PagePlatform.ANDROID and not page.web:
        native = AndroidAlarmService()
        playback = AndroidPlaybackBackend(native)
    try:
        demo = DemoReminder(storage_root, playback)
        event = demo.occurrence()
    except (OSError, sqlite3.Error):
        page.add(ft.Text("DEMO private storage could not be opened.", size=24))
        return

    tz = ensure_iana_timezone(DEFAULT_TIMEZONE)
    draft = draft_due_time(utc_now())
    card: ReminderCardView | None = None
    state: AndroidAlarmStatus | None = None
    observed: str | None = None
    message = ""
    checked_android = False
    busy = False
    speaking = False
    preparing = False
    voice_label = ""
    alert_label = ""
    editing_contact = False
    alert_syncing = False
    contact_phone = ft.TextField(label="Test caregiver phone (international format)")
    opt_in = ft.Checkbox(label="This caregiver explicitly agreed to WhatsApp reminder alerts.", value=False)
    deadline_task: asyncio.Task[None] | None = None
    origin = load_backend_origin()
    enter_origin = False
    origin_field = ft.TextField(label="Development backend HTTPS address")
    content = ft.Column(scroll=ft.ScrollMode.AUTO, expand=True, spacing=16)

    def local_label(value: datetime) -> str:
        return value.astimezone(tz).strftime("%d %b %Y, %H:%M:%S IST")

    def button(label: str, handler: Callable[[], Awaitable[None]]) -> ft.FilledButton:
        return ft.FilledButton(
            label,
            on_click=handler,
            height=64,
            disabled=busy,
            style=ft.ButtonStyle(text_style=ft.TextStyle(size=20)),
        )

    def render() -> None:
        content.controls = [ft.Text("DEMO · Android reminder", size=28, weight=ft.FontWeight.BOLD)]
        if card is not None and event is not None:
            content.controls.extend(
                [
                    ft.Text(card.medicine_name, size=36, weight=ft.FontWeight.BOLD),
                    ft.Text(card.instruction_text, size=26),
                    ft.Text(
                        f"Scheduled for {local_label(event.snoozed_until_utc or event.scheduled_at_utc)}",
                        size=24,
                    ),
                    ft.Text(voice_label, size=20),
                    button("Speak again / फिर सुनें", speak),
                    button("Medicine Taken / दवा ले ली", acknowledge),
                    *([button("Snooze / बाद में याद दिलाएँ", snooze),
                       ft.Text("DEMO snooze interval is 1 minute.", size=18)]
                      if event.status != ReminderStatus.UNCONFIRMED else []),
                    ft.Text(observed or "", size=18),
                    button("Back to DEMO", back),
                ]
            )
        else:
            due = (event.snoozed_until_utc or event.scheduled_at_utc) if event else draft
            content.controls.extend([
                ft.Text(MEDICINE_NAME, size=24),
                ft.Text(INSTRUCTIONS, size=20),
                ft.Text(f"Scheduled for {local_label(due)}", size=22),
                ft.Text(f"Active schedules in SQLite: {demo.active_schedule_count()}", size=18),
                ft.Text(f"Saved occurrences: {int(event is not None)}", size=18),
            ])
            if state:
                notification_label = {
                    "ready": "Allowed",
                    "permission_blocked": "Permission off",
                    "channel_blocked": "Reminder channel off",
                    "app_blocked": "App notifications off",
                }.get(state.notifications, "Unknown")
                alarm_label = "Registered" if state.registered else "None"
                if state.registered and state.mode == "inexact":
                    alarm_label = "Registered for inexact delivery. It may be late."
                elif state.registered and state.mode == "exact":
                    alarm_label = "Registered for exact delivery."
                access_label = "Allowed" if state.exact_access else "Off. Delivery will be inexact."
                content.controls.extend([
                    ft.Text(f"Notifications: {notification_label}", size=18),
                    ft.Text(f"Exact-alarm access: {access_label}", size=18),
                    ft.Text(f"Android alarm: {alarm_label}", size=18),
                ])
                if state.posted_at_ms is not None:
                    posted = datetime.fromtimestamp(state.posted_at_ms / 1000, UTC)
                    content.controls.append(
                        ft.Text(f"Android posted at {local_label(posted)}", size=18)
                    )
                if state.notifications == "permission_blocked":
                    content.controls.append(button("Allow notifications", request_notifications))
                if state.notifications != "ready":
                    content.controls.append(button("Open notification settings", notification_settings))
                if not state.exact_access:
                    content.controls.append(button("Open exact-alarm settings", exact_alarm_settings))
            else:
                status = (
                    "Android alarm status is unavailable on this device."
                    if checked_android or native is None
                    else "Checking Android alarm status…"
                )
                content.controls.append(ft.Text(status, size=18))
            if event is None:
                content.controls.extend([
                    ft.Text("Approve to save this one-time schedule.", size=20),
                    button("Approve DEMO schedule", approve),
                ])
            elif event.status == ReminderStatus.ACKNOWLEDGED and event.acknowledged_at_utc:
                content.controls.append(ft.Text(
                    f"Medicine Taken / दवा ले ली · {local_label(event.acknowledged_at_utc)}", size=26
                ))
            elif event.status == ReminderStatus.UNCONFIRMED:
                content.controls.extend([ft.Text("Reminder unconfirmed", size=24),
                                         button("Open due reminder in foreground", foreground)])
            elif event.status in (ReminderStatus.PENDING, ReminderStatus.SNOOZED):
                if event.snoozed_until_utc:
                    content.controls.append(ft.Text(f"Snoozed until {local_label(due)}", size=26))
                cached = demo.has_cached_speech()
                speech_state = "Speech saved for offline playback." if cached else "No cached speech."
                content.controls.append(ft.Text(speech_state, size=20))
                if not cached:
                    content.controls.append(button("Prepare speech online", prepare))
                if preparing:
                    content.controls.append(ft.Text("Preparing speech…", size=20))
                if native is not None and event.status == ReminderStatus.PENDING:
                    content.controls.append(button("Register same occurrence twice", register))
                content.controls.append(button("Open due reminder in foreground", foreground))
            if event:
                if enter_origin:
                    content.controls.append(origin_field)
                if alert_label:
                    content.controls.append(ft.Text(alert_label, size=22))
                content.controls.append(button("Sync caregiver alert", sync_alert))
                if editing_contact:
                    content.controls.extend([contact_phone, opt_in, button("Save test caregiver", save_contact)])
                else:
                    content.controls.append(button("Set up test caregiver", edit_contact))
            if native is not None:
                content.controls.append(button("Check Android status", check_status))
        if message:
            content.controls.append(ft.Semantics(content=ft.Text(message, size=18), live_region=True))
        page.update()

    async def refresh_status() -> None:
        nonlocal state, checked_android
        if native is None:
            return
        checked_android = True
        try:
            state = await native.status(event.id if event else demo.draft_id(draft))
        except (RuntimeError, TimeoutError, TypeError, ValueError):
            state = None

    async def register_twice() -> None:
        nonlocal message
        if event is None or native is None:
            return
        if (event.snoozed_until_utc or event.scheduled_at_utc) <= utc_now():
            message = "The scheduled time has passed. Open the reminder in the foreground."
            return
        spec = AlarmSpec.from_occurrence(event)
        try:
            await native.register(spec, demo.database_path)
            mode = await native.register(spec, demo.database_path)
            message = f"Android accepted the same occurrence twice for {mode} delivery."
        except (RuntimeError, TimeoutError, ValueError):
            message = "Android did not confirm both registrations. The schedule is saved in SQLite."

    async def approve() -> None:
        nonlocal event, draft, message, busy
        if busy or event is not None:
            return
        busy = True
        message = ""
        render()
        try:
            now = utc_now()
            event = demo.approve(draft, now)
            watch_deadline()
            await register_twice()
        except ValueError as exc:
            draft = draft_due_time(utc_now())
            message = str(exc)
        except (OSError, sqlite3.Error, RuntimeError):
            message = "The approved DEMO occurrence could not be saved."
        finally:
            await refresh_status()
            busy = False
            render()

    async def register() -> None:
        nonlocal busy
        if busy:
            return
        busy = True
        render()
        try:
            await register_twice()
        finally:
            await refresh_status()
            busy = False
            render()

    def watch_deadline() -> None:
        nonlocal deadline_task
        if deadline_task:
            deadline_task.cancel()
            deadline_task = None
        if event is None or event.status not in (ReminderStatus.PENDING, ReminderStatus.SNOOZED):
            return
        due = EscalationPolicy().escalation_deadline(
            event.scheduled_at_utc, event.snoozed_until_utc
        )

        async def elapsed() -> None:
            nonlocal event, alert_label
            await asyncio.sleep(max(0.0, (due - utc_now()).total_seconds()))
            with closing(DemoReminder(storage_root)) as checker:
                event = checker.evaluate_alert()
            if event and event.status == ReminderStatus.UNCONFIRMED:
                alert_label = (
                    "Unconfirmed reminder saved. Sync when connected to check the caregiver alert."
                )
                render()
                if origin and not card and not editing_contact:
                    await sync_alert()
            else:
                render()

        deadline_task = asyncio.create_task(elapsed())

    async def edit_contact() -> None:
        nonlocal editing_contact
        editing_contact = True
        render()

    async def save_contact() -> None:
        await update_alert(save=True)

    async def sync_alert() -> None:
        await update_alert(save=False)

    async def update_alert(*, save: bool) -> None:
        nonlocal event, origin, enter_origin, alert_syncing, alert_label, editing_contact
        if busy or alert_syncing:
            return
        event = demo.evaluate_alert()
        if enter_origin:
            origin = load_backend_origin(origin_field.value)
        if not origin:
            enter_origin = True
            alert_label = "Enter the development backend HTTPS address to sync."
            render()
            return
        api = CaresaarApiClient(origin, timeout_seconds=15)
        phone, consent = (contact_phone.value or "").strip(), bool(opt_in.value)
        if save and not (
            phone.startswith("+")
            and phone[1:].isascii()
            and phone[1:].isdigit()
            and 8 <= len(phone) <= 16
        ):
            alert_label = "Enter a valid international phone number."
            render()
            return
        alert_syncing = True
        alert_label = "Checking caregiver alert…"
        render()

        def update() -> str:
            worker = DemoReminder(storage_root)
            try:
                if save:
                    binding = worker.bind_alert(api)
                    api.register_caregiver(
                        str(binding.patient_id),
                        "DEMO primary caregiver",
                        phone,
                        whatsapp_opt_in_at=utc_now() if consent else None,
                    )
                    return (
                        "Test caregiver saved."
                        if consent
                        else "Test caregiver saved without WhatsApp opt-in."
                    )
                return worker.sync_alert(api)
            finally:
                worker.close()

        try:
            alert_label = await asyncio.to_thread(update)
            if save:
                editing_contact = False
                contact_phone.value = ""
                opt_in.value = False
        except ClientError as exc:
            alert_label = (
                "Backend unreachable. Reminder actions stay on this device. Sync after reconnect."
                if exc.kind == ErrorKind.NETWORK_UNAVAILABLE
                else f"Caregiver alert unavailable. {exc.message}"
            )
        except (OSError, ValueError, sqlite3.Error):
            alert_label = "Caregiver alert unavailable. Could not read the saved or server record."
        finally:
            alert_syncing = False
            render()

    async def prepare() -> None:
        nonlocal message, preparing, origin, enter_origin
        if preparing or event is None:
            return
        if enter_origin:
            origin = load_backend_origin(origin_field.value)
        if not origin:
            enter_origin = True
            message = "Enter the HTTPS address for the DEMO backend, then tap Prepare speech online."
            render()
            return
        backend_url = origin
        preparing = True
        message = ""
        render()

        def download() -> bool:
            # Use a separate connection while the due card remains available.
            worker = DemoReminder(storage_root)
            try:
                api = CaresaarApiClient(backend_url, bearer_token="dev:reminder-demo")
                return worker.prepare_speech(api) is not None
            finally:
                worker.close()

        try:
            saved = await asyncio.to_thread(download)
            message = ("Speech saved for offline playback." if saved else
                       "The backend could not prepare matching speech. The card is available offline.")
        except (ClientError, OSError, ValueError, sqlite3.Error):
            message = "Speech preparation failed. Check the connection and try again."
        finally:
            preparing = False
            render()

    async def speak() -> None:
        nonlocal voice_label, speaking
        shown = card
        if shown is None or speaking or busy:
            return
        speaking = True
        voice_label = "Starting voice…"
        render()
        try:
            spoken = await asyncio.to_thread(demo.open_due, shown.event_id)
            if card is shown:
                voice_label = spoken.playback.detail if spoken else "Voice unavailable."
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            if card is shown:
                voice_label = "Voice unavailable. You can still use this reminder."
        finally:
            if card is shown:
                speaking = False
                render()

    async def open_card(occurrence_id: str, label: str) -> None:
        nonlocal card, event, observed, message, voice_label, speaking
        if busy or (card and card.event_id == occurrence_id):
            return
        now = utc_now()
        try:
            event = demo.occurrence()
            card = demo.open_due(occurrence_id, now, autoplay=False)
            automatic = bool(card and event and demo.claim_announcement(event))
        except (ValueError, sqlite3.Error):
            card = None
            observed = None
            message = "The saved reminder could not be read from SQLite."
            render()
            return
        message = "" if card else "The saved reminder is unavailable or has not reached its due time."
        observed = f"{label} at {local_label(now)}" if card else None
        voice_label = "Tap Speak again to hear this reminder."
        speaking = False
        render()
        if automatic:
            await speak()

    async def foreground() -> None:
        if event is not None:
            await open_card(event.id, "Opened in foreground")

    async def notification_tap() -> None:
        if native is None:
            return
        try:
            occurrence_id = await native.take_notification_tap()
        except (RuntimeError, TimeoutError, ValueError):
            return
        if occurrence_id:
            await open_card(occurrence_id, "Opened from Android notification")

    async def reconcile() -> None:
        nonlocal message
        if native and event:
            try:
                await native.reconcile(event, demo.database_path, utc_now())
            except (RuntimeError, TimeoutError, TypeError, ValueError):
                message = "The reminder is saved. Android alarm update is pending. Check Android status to retry."
        await refresh_status()

    async def act(taken: bool) -> None:
        nonlocal card, event, busy, message, speaking
        if card is None or busy:
            return
        shown = card
        busy = True
        render()
        try:
            action = demo.acknowledge if taken else demo.snooze
            event = await asyncio.to_thread(action, shown.event_id)
            watch_deadline()
            card = None
            speaking = False
            message = ""
            await reconcile()
        except (ValueError, sqlite3.Error, KeyError):
            message = "Could not save this action. Reopen the reminder and try again."
        finally:
            busy = False
            render()

    async def acknowledge() -> None:
        await act(True)

    async def snooze() -> None:
        await act(False)

    async def back() -> None:
        nonlocal card, speaking
        card = None
        speaking = False
        await stop_voice()
        await refresh_status()
        render()

    async def check_status() -> None:
        await reconcile()
        render()

    async def settings(action: str) -> None:
        nonlocal message
        if native is None:
            return
        try:
            await native.open_settings(action)
        except (RuntimeError, TimeoutError, ValueError):
            message = "Could not open Android settings."
        await refresh_status()
        render()

    async def request_notifications() -> None:
        await settings("requestNotifications")

    async def notification_settings() -> None:
        await settings("notificationSettings")

    async def exact_alarm_settings() -> None:
        await settings("exactAlarmSettings")

    async def stop_voice() -> None:
        if native:
            try:
                await native.stop_voice()
            except (RuntimeError, TimeoutError):
                pass  # Activity detachment also releases native audio resources.

    async def on_resume(e: ft.AppLifecycleStateChangeEvent) -> None:
        nonlocal event
        if e.state == ft.AppLifecycleState.PAUSE and card:
            await stop_voice()
        if e.state == ft.AppLifecycleState.RESUME:
            event = demo.evaluate_alert()
            watch_deadline()
            await reconcile()
            await notification_tap()
            render()
            if origin and event and event.status == ReminderStatus.UNCONFIRMED and not card and not editing_contact:
                await sync_alert()

    async def close() -> None:
        if deadline_task:
            deadline_task.cancel()
        demo.close()

    if native is not None:
        native.on_notification_tap = notification_tap
        page.on_app_lifecycle_state_change = on_resume
    page.on_close = close
    page.add(content)
    event = demo.evaluate_alert()
    watch_deadline()
    render()
    await check_status()
    await notification_tap()
