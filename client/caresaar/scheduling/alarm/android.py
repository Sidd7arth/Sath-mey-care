"""Flet service for the Android reminder checkpoint."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import flet as ft

from caresaar.scheduling.alarm.scheduler import AlarmSpec


@dataclass(frozen=True)
class AndroidAlarmStatus:
    notifications: str
    exact_access: bool
    registered: bool
    mode: str | None
    posted_at_ms: int | None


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
        if (
            not isinstance(notifications, str)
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

    async def open_settings(self, setting: str) -> None:
        await self._call(setting)

    async def take_notification_tap(self) -> str | None:
        occurrence_id = await self._call("takeTap")
        return occurrence_id if isinstance(occurrence_id, str) else None
