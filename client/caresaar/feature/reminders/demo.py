"""Approval and offline card for one isolated development reminder."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid5

from caresaar.audio.playback.player import AudioPlaybackBackend, OfflineReminderAudioManager
from caresaar.core.error.errors import ClientError, ErrorKind
from caresaar.core.network.api_client import CaresaarApiClient, RemoteDemoBinding
from caresaar.core.time.clock import DEFAULT_TIMEZONE, ensure_iana_timezone, utc_now
from caresaar.data.local.database import LocalDatabase
from caresaar.domain.model.models import (
    ConfirmedMedication,
    MedicationSchedule,
    PatientProfile,
    ReminderEvent,
    ReminderStatus,
)
from caresaar.feature.caregiver.presenter import format_honest_notification_status
from caresaar.feature.reminders.presenter import ReminderCardView, ReminderExperiencePresenter
from caresaar.scheduling.alarm.scheduler import LocalAlarmCoordinator, stable_occurrence_id
from caresaar.scheduling.worker.sync_worker import ReminderSyncWorker

PATIENT_ID = "reminder-demo-patient"
SCHEDULE_ID = "reminder-demo-schedule"
MEDICINE_NAME = "DEMO Medicine"
TTS_FIXTURE_UUID = "2e2a6e67-67bb-48cd-972f-11c11d7b6fb2"
DEMO_SNOOZE_MINUTES = 1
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


class _DemoEventSync:
    """Translate only this approved fixture's legacy IDs at the HTTP boundary."""

    def __init__(self, api: CaresaarApiClient, binding: RemoteDemoBinding, event_id: str) -> None:
        self.api, self.binding, self.event_id = api, binding, event_id

    def sync_reminder_events(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        wire = []
        for event in events:
            if (event["event_id"], event["patient_id"], event["schedule_id"]) != (
                self.event_id,
                PATIENT_ID,
                SCHEDULE_ID,
            ):
                raise ValueError("Unexpected occurrence in the isolated DEMO outbox.")
            wire.append(
                dict(
                    event,
                    patient_id=str(self.binding.patient_id),
                    schedule_id=str(self.binding.schedule_id),
                    event_id=str(self.binding.event_id),
                    idempotency_key=f"demo:{self.binding.event_id}",
                )
            )
        response = self.api.sync_reminder_events(wire)
        rows = response.get("events")
        if not isinstance(rows, list):
            raise ClientError(ErrorKind.SERVER_ERROR, "Missing DEMO sync receipt.")
        receipts = [
            dict(row, id=self.event_id)
            for row in rows
            if isinstance(row, dict) and row.get("id") == str(self.binding.event_id)
        ]
        return {"events": receipts}


class DemoReminder:
    def __init__(self, storage: Path, playback: AudioPlaybackBackend | None = None) -> None:
        self.database_path = storage / "reminder-demo" / "reminders.sqlite3"
        self._db = LocalDatabase(self.database_path)
        self._audio = OfflineReminderAudioManager(self._db, self.database_path.parent / "audio", playback)
        self._presenter = ReminderExperiencePresenter(self._db, self._audio)

    def close(self) -> None:
        self._db.close()

    def active_schedule_count(self) -> int:
        return len(self._db.list_active_schedules(PATIENT_ID))

    @staticmethod
    def draft_id(due: datetime) -> str:
        return stable_occurrence_id(SCHEDULE_ID, due.date(), due.strftime("%H:%M"), 1)[0]

    def occurrence(self) -> ReminderEvent | None:
        events = self._db.list_upcoming_events(PATIENT_ID, statuses=tuple(ReminderStatus))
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

    def speech_context(self) -> tuple[str, int, str, str]:
        event = self.occurrence()
        patient = self._db.get_primary_patient()
        if event is None or patient is None or patient.id != PATIENT_ID:
            raise ValueError("Approve the DEMO schedule before preparing speech.")
        row = self._db.get_reminder_payload(event.id)
        if (
            not row
            or not row["is_active"]
            or row["med_name"] != MEDICINE_NAME
            or row["dose_instruction"] != INSTRUCTIONS
        ):
            raise ValueError("This occurrence does not match the approved DEMO instruction.")
        return (
            event.schedule_id,
            row["schedule_version"],
            event.scheduled_local_time[11:16],
            patient.preferred_language,
        )

    def has_cached_speech(self) -> bool:
        return self._audio.cached_path(*self.speech_context()) is not None

    def prepare_speech(self, api: CaresaarApiClient) -> Path | None:
        schedule_id, version, hh_mm, lang = self.speech_context()
        if lang == "hi":
            text = f"DEMO जी, {hh_mm}। {MEDICINE_NAME}। {INSTRUCTIONS}"
        else:
            text = f"Reminder for DEMO at {hh_mm}. {MEDICINE_NAME}. {INSTRUCTIONS}"
        return self._audio.prefetch_schedule_audio(
            api,
            schedule_id=schedule_id,
            schedule_version=version,
            remote_id=TTS_FIXTURE_UUID,
            local_time=hh_mm,
            language=lang,
            expected_text=text,
        )

    def evaluate_alert(self, now: datetime | None = None) -> ReminderEvent | None:
        ReminderSyncWorker(self._db).evaluate_overdue_events(PATIENT_ID, now_utc=now)
        return self.occurrence()

    def bind_alert(self, api: CaresaarApiClient) -> RemoteDemoBinding:
        event = self.occurrence()
        schedules = self._db.list_active_schedules(PATIENT_ID)
        if event is None or len(schedules) != 1:
            raise ValueError("Approve the DEMO schedule before linking a caregiver.")
        approved = schedules[0].confirmed_at_utc
        namespace = uuid5(UUID(event.id), approved.astimezone(UTC).isoformat())
        api.set_bearer_token(f"dev:reminder-demo-{namespace}")
        return api.bind_demo_approval(event.id, event.scheduled_at_utc, approved)

    def sync_alert(self, api: CaresaarApiClient, now: datetime | None = None) -> str:
        event = self.evaluate_alert(now)
        if event is None:
            return "Approve the DEMO schedule first."
        binding = self.bind_alert(api)
        worker = ReminderSyncWorker(self._db, _DemoEventSync(api, binding, event.id))
        if worker.sync_pending().failed:
            return "Caregiver alert status unavailable. The backend did not confirm reminder sync."
        for attempt in api.list_notifications(str(binding.patient_id)):
            if attempt.reminder_event_id == str(binding.event_id):
                return format_honest_notification_status(attempt)
        if event.status == ReminderStatus.ACKNOWLEDGED:
            return "Medicine Taken recorded. No caregiver alert."
        return "No caregiver alert has been submitted."

    def claim_announcement(self, event: ReminderEvent) -> bool:
        return self._db.claim_announcement(event)

    def acknowledge(self, event_id: str, now: datetime | None = None) -> ReminderEvent:
        return self._presenter.mark_medicine_taken(event_id, now)

    def snooze(self, event_id: str, now: datetime | None = None) -> ReminderEvent:
        return self._presenter.snooze(event_id, DEMO_SNOOZE_MINUTES, now)

    def open_due(
        self, occurrence_id: str, now: datetime | None = None, *, autoplay: bool = True
    ) -> ReminderCardView | None:
        event = self.occurrence()
        if (
            event is None
            or event.id != occurrence_id
            or event.status not in (ReminderStatus.PENDING, ReminderStatus.SNOOZED, ReminderStatus.UNCONFIRMED)
            or (event.snoozed_until_utc or event.scheduled_at_utc) > (now or utc_now())
        ):
            return None
        return self._presenter.open_due_reminder(
            event.id, language=self.speech_context()[3], autoplay=autoplay
        )
