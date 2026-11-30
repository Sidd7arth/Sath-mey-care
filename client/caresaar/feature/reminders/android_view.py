"""Development-only approval, permission, and offline reminder screens."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

import flet as ft

from caresaar.core.time.clock import DEFAULT_TIMEZONE, ensure_iana_timezone, utc_now
from caresaar.feature.reminders.demo import (
    INSTRUCTIONS,
    MEDICINE_NAME,
    DemoReminder,
    draft_due_time,
)
from caresaar.feature.reminders.presenter import ReminderCardView
from caresaar.scheduling.alarm.android import AndroidAlarmService, AndroidAlarmStatus
from caresaar.scheduling.alarm.scheduler import AlarmSpec


async def show_reminder_demo(page: ft.Page) -> None:
    page.title = "Caresaar DEMO"
    page.theme_mode = ft.ThemeMode.LIGHT
    page.padding = 24
    storage = os.getenv("FLET_APP_STORAGE_DATA")
    if not storage:
        page.add(ft.Text("DEMO private storage is unavailable.", size=24))
        return
    try:
        demo = DemoReminder(Path(storage))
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
    native: AndroidAlarmService | None = None
    content = ft.Column(scroll=ft.ScrollMode.AUTO, expand=True, spacing=16)

    def local_label(value: datetime) -> str:
        return value.astimezone(tz).strftime("%d %b %Y, %H:%M:%S IST")

    def button(label: str, handler: Callable[[], Awaitable[None]]) -> ft.FilledButton:
        return ft.FilledButton(label, on_click=handler, height=52, disabled=busy)

    def render() -> None:
        content.controls = [ft.Text("DEMO · Android reminder", size=28, weight=ft.FontWeight.BOLD)]
        if card is not None and event is not None:
            content.controls.extend([
                ft.Text(card.medicine_name, size=36, weight=ft.FontWeight.BOLD),
                ft.Text(card.instruction_text, size=26),
                ft.Text(f"Scheduled for {local_label(event.scheduled_at_utc)}", size=24),
                ft.Text(observed or "", size=18),
                button("Back to DEMO", back),
            ])
        else:
            due = event.scheduled_at_utc if event else draft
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
            else:
                if native is not None:
                    content.controls.append(button("Register same occurrence twice", register))
                content.controls.append(button("Open due reminder in foreground", foreground))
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
        if event.scheduled_at_utc <= utc_now():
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

    def open_card(occurrence_id: str, label: str) -> None:
        nonlocal card, observed, message
        now = utc_now()
        try:
            card = demo.open_due(occurrence_id, now)
        except sqlite3.Error:
            card = None
            observed = None
            message = "The saved reminder could not be read from SQLite."
            return
        message = "" if card else "The saved reminder is unavailable or has not reached its due time."
        observed = f"{label} at {local_label(now)}" if card else None

    async def foreground() -> None:
        if event is not None:
            open_card(event.id, "Opened in foreground")
        render()

    async def notification_tap() -> None:
        if native is None:
            return
        try:
            occurrence_id = await native.take_notification_tap()
        except (RuntimeError, TimeoutError, ValueError):
            return
        if occurrence_id:
            open_card(occurrence_id, "Opened from Android notification")
            render()

    async def back() -> None:
        nonlocal card
        card = None
        await refresh_status()
        render()

    async def check_status() -> None:
        await refresh_status()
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

    async def on_resume(e: ft.AppLifecycleStateChangeEvent) -> None:
        if e.state == ft.AppLifecycleState.RESUME:
            await refresh_status()
            await notification_tap()
            render()

    async def close() -> None:
        demo.close()

    if page.platform == ft.PagePlatform.ANDROID and not page.web:
        native = AndroidAlarmService(on_notification_tap=notification_tap)
        page.on_app_lifecycle_state_change = on_resume
    page.on_close = close
    page.add(content)
    render()
    await refresh_status()
    render()
    await notification_tap()
