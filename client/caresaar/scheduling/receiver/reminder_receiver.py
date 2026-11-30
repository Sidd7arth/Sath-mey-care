"""Offline-safe reminder receiver that reads only from SQLite (zero network calls)."""

from __future__ import annotations

from dataclasses import dataclass

from caresaar.data.local.database import LocalDatabase


@dataclass(frozen=True)
class DueReminderDisplay:
    event_id: str
    patient_id: str
    schedule_id: str
    medicine_name: str
    strength: str | None
    formulation: str | None
    dose_instruction: str | None
    food_instruction: str | None
    scheduled_local_time: str
    status: str
    image_path: str | None
    image_match_status: str
    schedule_version: int


class ReminderReceiver:
    """Handles due reminder wakeups strictly from local SQLite state."""

    def __init__(self, db: LocalDatabase) -> None:
        self._db = db

    def load_due_reminder(self, event_id: str) -> DueReminderDisplay | None:
        row = self._db.get_reminder_payload(event_id)
        if row is None:
            return None
        if row["status"] in ("ACKNOWLEDGED", "CANCELLED") or not row["is_active"]:
            return None
        return DueReminderDisplay(
            event_id=str(row["id"]),
            patient_id=str(row["patient_id"]),
            schedule_id=str(row["schedule_id"]),
            medicine_name=str(row["med_name"]),
            strength=row["strength"],
            formulation=row["formulation"],
            dose_instruction=row["dose_instruction"],
            food_instruction=row["food_instruction"],
            scheduled_local_time=str(row["scheduled_local_time"]),
            status=str(row["status"]),
            image_path=row["image_path"],
            image_match_status=str(row["image_match_status"]),
            schedule_version=int(row["schedule_version"]),
        )
