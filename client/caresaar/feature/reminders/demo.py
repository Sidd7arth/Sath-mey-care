"""Approval and offline card for one isolated development reminder."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

from caresaar.audio.playback.player import OfflineReminderAudioManager
from caresaar.core.time.clock import DEFAULT_TIMEZONE, ensure_iana_timezone, utc_now
from caresaar.data.local.database import LocalDatabase
from caresaar.domain.model.models import (
    ConfirmedMedication,
    MedicationSchedule,
    PatientProfile,
    ReminderEvent,
)
from caresaar.feature.reminders.presenter import ReminderCardView, ReminderExperiencePresenter
from caresaar.scheduling.alarm.scheduler import LocalAlarmCoordinator, stable_occurrence_id

PATIENT_ID = "reminder-demo-patient"
SCHEDULE_ID = "reminder-demo-schedule"
MEDICINE_NAME = "DEMO Medicine"
INSTRUCTIONS = "Practice reminder only. No medicine is needed."


def demo_enabled() -> bool:
    assets_dir = os.getenv("FLET_ASSETS_DIR")
    if assets_dir:
        try:
            return (Path(assets_dir) / "reminder-demo.txt").read_text().strip() == "DEMO"
        except (OSError, UnicodeError):
            pass
    return False


def draft_due_time(now: datetime) -> datetime:
    local_now = now.astimezone(ensure_iana_timezone(DEFAULT_TIMEZONE))
    return (local_now + timedelta(minutes=3)).replace(second=0, microsecond=0)


class DemoReminder:
    def __init__(self, storage: Path) -> None:
        self.database_path = storage / "reminder-demo" / "reminders.sqlite3"
        self._db = LocalDatabase(self.database_path)
        self._presenter = ReminderExperiencePresenter(
            self._db, OfflineReminderAudioManager(self._db, self.database_path.parent / "audio")
        )

    def close(self) -> None:
        self._db.close()

    def active_schedule_count(self) -> int:
        return len(self._db.list_active_schedules(PATIENT_ID))

    @staticmethod
    def draft_id(due: datetime) -> str:
        return stable_occurrence_id(SCHEDULE_ID, due.date(), due.strftime("%H:%M"), 1)[0]

    def occurrence(self) -> ReminderEvent | None:
        events = self._db.list_upcoming_events(PATIENT_ID)
        if events:
            return events[0]

        # Recover an approval if the app stopped between the two SQLite commits.
        schedules = self._db.list_active_schedules(PATIENT_ID)
        if not schedules:
            return None
        events = LocalAlarmCoordinator.persist_for_patient(
            self._db, PATIENT_ID, from_utc=schedules[0].confirmed_at_utc, horizon_days=2
        )
        return events[0] if events else None

    def approve(self, due: datetime, now: datetime) -> ReminderEvent:
        event = self.occurrence()
        if event is not None:
            return event
        if due <= now:
            raise ValueError("The draft time has passed. Review the new time before approval.")
        self._db.upsert_patient(PatientProfile(id=PATIENT_ID, display_name="DEMO"))
        self._db.save_confirmed_medication_and_schedule(
            ConfirmedMedication(
                id="reminder-demo-medication",
                patient_id=PATIENT_ID,
                prescription_id="reminder-demo-prescription",
                name=MEDICINE_NAME,
                dose_instruction=INSTRUCTIONS,
                source_quote="DEMO synthetic reminder",
                confirmed_at_utc=now,
            ),
            MedicationSchedule(
                id=SCHEDULE_ID,
                medication_id="reminder-demo-medication",
                patient_id=PATIENT_ID,
                frequency="once_daily",
                local_times=(due.strftime("%H:%M"),),
                start_date=due.date(),
                end_date=due.date(),
                timezone=DEFAULT_TIMEZONE,
                confirmed_at_utc=now,
            ),
        )
        event = self.occurrence()
        if event is None:
            raise RuntimeError("The approved DEMO occurrence could not be saved.")
        return event

    def open_due(self, occurrence_id: str, now: datetime | None = None) -> ReminderCardView | None:
        event = self.occurrence()
        if (
            event is None
            or event.id != occurrence_id
            or event.scheduled_at_utc > (now or utc_now())
        ):
            return None
        return self._presenter.open_due_reminder(event.id, autoplay=False)
