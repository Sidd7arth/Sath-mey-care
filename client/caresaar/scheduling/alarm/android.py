"""Flet service for the Android reminder checkpoint."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import flet as ft

from caresaar.audio.playback.player import PlaybackInterrupted
from caresaar.domain.model.models import ReminderEvent, ReminderStatus
from caresaar.scheduling.alarm.scheduler import AlarmSpec


@dataclass(frozen=True)
class AndroidAlarmStatus:
    notifications: str
    exact_access: bool
    registered: bool
    mode: str | None
    posted_at_ms: int | None
    trigger_at_ms: int | None


@ft.control("CaresaarAlarm")
class AndroidAlarmService(ft.Service):
    on_notification_tap: ft.EventHandler[ft.ControlEvent] | None = None

    async def _call(self, method: str, **args: str | int) -> object:
        result: object = await self._invoke_method(method, args, timeout=8)
        return result

    async def status(self, occurrence_id: str) -> AndroidAlarmStatus:
        state = await self._call("status", id=occurrence_id)
        if not isinstance(state, dict):
            raise TypeError("Android alarm service returned no status")
        notifications = state.get("notifications")
        exact_access = state.get("exactAccess")
        registered = state.get("registered")
        mode = state.get("mode")
        posted_at_ms = state.get("postedAtMs")
        trigger = state.get("triggerAtMs")
        if (
            (trigger is not None and type(trigger) is not int)
            or not isinstance(notifications, str)
            or not isinstance(exact_access, bool)
            or not isinstance(registered, bool)
            or (mode is not None and mode not in ("exact", "inexact"))
            or (posted_at_ms is not None and type(posted_at_ms) is not int)
        ):
            raise ValueError("Android alarm service returned an invalid status")
        return AndroidAlarmStatus(
            notifications=notifications,
            exact_access=exact_access,
            registered=registered,
            mode=mode,
            posted_at_ms=posted_at_ms,
            trigger_at_ms=trigger,
        )

    async def register(self, spec: AlarmSpec, database_path: Path) -> str:
        mode = await self._call(
            "register",
            id=spec.occurrence_id,
            triggerAtMs=int(spec.trigger_at_utc.timestamp() * 1000),
            scheduledAtUtc=spec.trigger_at_utc.isoformat(),
            databasePath=str(database_path),
        )
        if mode not in ("exact", "inexact"):
            raise RuntimeError("Android alarm service returned no registration mode")
        return str(mode)

    async def reconcile(self, event: ReminderEvent, database_path: Path, now: datetime) -> None:
        if event.status in (ReminderStatus.ACKNOWLEDGED, ReminderStatus.CANCELLED):
            await self.cancel(event.id)
            return
        spec = AlarmSpec.from_occurrence(event)
        if (
            event.status not in (ReminderStatus.PENDING, ReminderStatus.SNOOZED)
            or spec.trigger_at_utc <= now
        ):
            return
        state = await self.status(event.id)
        if not state.registered or state.trigger_at_ms != int(
            spec.trigger_at_utc.timestamp() * 1000
        ):
            await self.register(spec, database_path)

    async def cancel(self, occurrence_id: str) -> None:
        await self._call("cancel", id=occurrence_id)

    async def stop_voice(self) -> None:
        await self._call("stopVoice")

    async def voice(self, method: str, **args: str) -> object:
        return await self._invoke_method(method, args, timeout=55)

    async def open_settings(self, setting: str) -> None:
        await self._call(setting)

    async def take_notification_tap(self) -> str | None:
        occurrence_id = await self._call("takeTap")
        return occurrence_id if isinstance(occurrence_id, str) else None


class AndroidPlaybackBackend:
    """Calls Flet on its event loop from the presenter's playback worker."""

    def __init__(self, service: AndroidAlarmService) -> None:
        self.service = service
        self.loop = asyncio.get_running_loop()

    def _play(self, method: str, **args: str) -> bool:
        result = asyncio.run_coroutine_threadsafe(
            self.service.voice(method, **args), self.loop
        ).result(timeout=60)
        if result == "stopped":
            raise PlaybackInterrupted()
        return result == "completed"

    def play_file(self, path: Path) -> None:
        if not self._play("playClip", path=str(path)):
            raise RuntimeError("Cached speech could not play.")

    def speak_system_tts(self, text: str, language: str) -> bool:
        return self._play("systemSpeech", text=text, language=language)

    def stop_and_release(self) -> None:
        asyncio.run_coroutine_threadsafe(self.service.stop_voice(), self.loop).result(timeout=60)
