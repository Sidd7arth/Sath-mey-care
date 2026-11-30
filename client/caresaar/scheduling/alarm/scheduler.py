"""Idempotent local reminder occurrence generation and alarm registration."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Protocol
from uuid import NAMESPACE_URL, uuid5

from caresaar.core.time.clock import ensure_iana_timezone, wall_clock_to_utc
from caresaar.data.local.database import LocalDatabase
from caresaar.domain.model.models import MedicationSchedule, ReminderEvent, ReminderStatus


@dataclass(frozen=True)
class AlarmSpec:
    occurrence_id: str
    schedule_id: str
    trigger_at_utc: datetime
    idempotency_key: str

    @classmethod
    def from_occurrence(cls, event: ReminderEvent) -> AlarmSpec:
        return cls(
            occurrence_id=event.id,
            schedule_id=event.schedule_id,
            trigger_at_utc=event.snoozed_until_utc or event.scheduled_at_utc,
            idempotency_key=event.idempotency_key,
        )


class AlarmBackend(Protocol):
    def schedule_exact(self, spec: AlarmSpec) -> None: ...
    def cancel(self, occurrence_id: str) -> None: ...


class InMemoryAlarmBackend:
    """Deterministic idempotent alarm registry for local scheduling & verification."""

    def __init__(self) -> None:
        self.registered: dict[str, AlarmSpec] = {}

    def schedule_exact(self, spec: AlarmSpec) -> None:
        self.registered[spec.occurrence_id] = spec

    def cancel(self, occurrence_id: str) -> None:
        self.registered.pop(occurrence_id, None)


def stable_occurrence_id(
    schedule_id: str,
    local_day: date,
    hh_mm: str,
    schedule_version: int,
) -> tuple[str, str]:
    """Produce stable deterministic UUID and idempotency key preventing duplicates."""
    key = f"{schedule_id}:{local_day.isoformat()}T{hh_mm}:v{schedule_version}"
    occurrence_id = str(uuid5(NAMESPACE_URL, f"caresaar:reminder:{key}"))
    return occurrence_id, key


class LocalAlarmCoordinator:
    """Persists occurrences to SQLite first, then registers idempotent local alarms."""

    def __init__(self, db: LocalDatabase, backend: AlarmBackend) -> None:
        self._db = db
        self._backend = backend

    def schedule_for_patient(
        self,
        patient_id: str,
        *,
        from_utc: datetime,
        horizon_days: int = 2,
    ) -> list[ReminderEvent]:
        created = self.persist_for_patient(
            self._db, patient_id, from_utc=from_utc, horizon_days=horizon_days
        )
        for event in created:
            if event.status not in (ReminderStatus.PENDING, ReminderStatus.SNOOZED):
                continue
            self._backend.schedule_exact(AlarmSpec.from_occurrence(event))
        return created

    @classmethod
    def persist_for_patient(
        cls,
        db: LocalDatabase,
        patient_id: str,
        *,
        from_utc: datetime,
        horizon_days: int = 2,
    ) -> list[ReminderEvent]:
        """Prepare durable occurrences before a synchronous or async platform call."""
        created: list[ReminderEvent] = []
        for sched in db.list_active_schedules(patient_id):
            created.extend(
                cls._expand_occurrences(sched=sched, from_utc=from_utc, horizon_days=horizon_days)
            )
        persisted = []
        for event in created:
            db.upsert_reminder_event(event)
            stored = db.get_reminder_event(event.id)
            if stored is not None:
                persisted.append(stored)
        return persisted

    def restore_after_reboot(self, patient_id: str) -> int:
        """Re-register persisted PENDING and SNOOZED events from SQLite after reboot/restart."""
        upcoming = self._db.list_upcoming_events(patient_id)
        for event in upcoming:
            self._backend.schedule_exact(AlarmSpec.from_occurrence(event))
        return len(upcoming)

    def handle_schedule_cancelled_or_edited(
        self,
        schedule_id: str,
        effective_from_utc: datetime,
    ) -> list[str]:
        """Cancel future persisted reminders and remove their registered alarms."""
        cancelled_ids = self._db.cancel_future_events_for_schedule(
            schedule_id,
            effective_from_utc,
        )
        for eid in cancelled_ids:
            self._backend.cancel(eid)
        return cancelled_ids

    @staticmethod
    def _expand_occurrences(
        *,
        sched: MedicationSchedule,
        from_utc: datetime,
        horizon_days: int,
    ) -> list[ReminderEvent]:
        tz = ensure_iana_timezone(sched.timezone)
        start_local_day = from_utc.astimezone(tz).date()
        results: list[ReminderEvent] = []

        for offset in range(horizon_days):
            local_day = start_local_day + timedelta(days=offset)
            if sched.start_date and local_day < sched.start_date:
                continue
            if sched.end_date and local_day > sched.end_date:
                continue

            for hh_mm in sched.local_times:
                due_utc = wall_clock_to_utc(local_day, hh_mm, sched.timezone)
                if due_utc < from_utc.astimezone(UTC):
                    continue
                occurrence_id, idemp_key = stable_occurrence_id(
                    sched.id,
                    local_day,
                    hh_mm,
                    sched.schedule_version,
                )
                local_iso = due_utc.astimezone(tz).isoformat()
                event = ReminderEvent(
                    id=occurrence_id,
                    patient_id=sched.patient_id,
                    schedule_id=sched.id,
                    scheduled_at_utc=due_utc,
                    scheduled_local_time=local_iso,
                    status=ReminderStatus.PENDING,
                    idempotency_key=idemp_key,
                )
                results.append(event)
        return results
