"""Tests for local reminder occurrence generation, state transitions, reboot recovery, and outbox sync."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from caresaar.core.network.api_client import CaresaarApiClient
from caresaar.data.local.database import LocalDatabase
from caresaar.domain.model.models import (
    ConfirmedMedication,
    MedicationSchedule,
    PatientProfile,
    ReminderStatus,
)
from caresaar.scheduling.alarm.scheduler import InMemoryAlarmBackend, LocalAlarmCoordinator
from caresaar.scheduling.receiver.reminder_receiver import ReminderReceiver
from caresaar.scheduling.state.state_machine import EscalationPolicy, validate_transition
from caresaar.scheduling.worker.sync_worker import ReminderSyncWorker


def _seed_confirmed_schedule(db: LocalDatabase) -> None:
    db.upsert_patient(PatientProfile(id="pat-1", display_name="Ramesh", timezone="Asia/Kolkata"))
    db.save_confirmed_medication_and_schedule(
        ConfirmedMedication(
            id="med-1",
            patient_id="pat-1",
            prescription_id="rx-1",
            name="Metformin",
            strength="500 mg",
            formulation="tablet",
            dose_instruction="1 tablet",
            source_quote="night after dinner",
        ),
        MedicationSchedule(
            id="sched-1",
            medication_id="med-1",
            patient_id="pat-1",
            frequency="twice_daily",
            local_times=("08:30", "20:30"),
            food_instruction="after_food",
            timezone="Asia/Kolkata",
        ),
    )


def test_idempotent_alarm_registration_reboot_restore_and_cancel() -> None:
    db = LocalDatabase(":memory:")
    try:
        _seed_confirmed_schedule(db)
        alarms = InMemoryAlarmBackend()
        coord = LocalAlarmCoordinator(db, alarms)

        # 2026-11-30 02:00 UTC = 07:30 IST (+05:30)
        now_utc = datetime(2026, 11, 30, 2, 0, tzinfo=UTC)
        created_first = coord.schedule_for_patient("pat-1", from_utc=now_utc, horizon_days=1)
        assert len(created_first) == 2
        assert len(alarms.registered) == 2

        # Repeated scheduling must not duplicate alarms
        coord.schedule_for_patient("pat-1", from_utc=now_utc, horizon_days=1)
        assert len(alarms.registered) == 2
        assert len(db.list_upcoming_events("pat-1")) == 2

        # Offline receiver loads local payload without network
        receiver = ReminderReceiver(db)
        due = receiver.load_due_reminder(created_first[0].id)
        assert due is not None
        assert due.medicine_name == "Metformin"
        assert due.strength == "500 mg"

        # Simulate process restart / reboot clearing in-memory alarms, then restore from SQLite
        alarms.registered.clear()
        restored_count = coord.restore_after_reboot("pat-1")
        assert restored_count == 2
        assert len(alarms.registered) == 2

        # Cancel future events on schedule edit
        cancelled = coord.handle_schedule_cancelled_or_edited("sched-1", now_utc)
        assert len(cancelled) == 2
        assert len(alarms.registered) == 0
    finally:
        db.close()


def test_state_machine_snooze_unconfirmed_and_outbox_retry_sync() -> None:
    with pytest.raises(ValueError):
        validate_transition(ReminderStatus.ACKNOWLEDGED, ReminderStatus.UNCONFIRMED)

    db = LocalDatabase(":memory:")
    try:
        _seed_confirmed_schedule(db)
        alarms = InMemoryAlarmBackend()
        coord = LocalAlarmCoordinator(db, alarms)
        start_utc = datetime(2026, 11, 30, 2, 0, tzinfo=UTC)
        events = coord.schedule_for_patient("pat-1", from_utc=start_utc, horizon_days=1)
        morning_evt, evening_evt = events[0], events[1]

        fail_mode = True
        synced_batches: list[list[dict[str, object]]] = []

        def handler(req: httpx.Request) -> httpx.Response:
            if fail_mode:
                raise httpx.ConnectError("offline")
            import json

            body = json.loads(req.content.decode("utf-8"))
            synced_batches.append(body["events"])
            return httpx.Response(200, json={"synced_count": len(body["events"]), "events": [{"id": e["event_id"]} for e in body["events"]]})

        worker = ReminderSyncWorker(
            db=db,
            api=CaresaarApiClient(transport=httpx.MockTransport(handler)),
            policy=EscalationPolicy(initial_grace_minutes=15, retry_interval_minutes=15, max_retries=2),
        )

        # Snooze morning event while offline
        snoozed = worker.snooze_event(
            morning_evt.id,
            minutes=15,
            now_utc=morning_evt.scheduled_at_utc + timedelta(minutes=2),
        )
        assert snoozed.status == ReminderStatus.SNOOZED

        # Acknowledge morning event offline -> queued to outbox
        acked = db.acknowledge_reminder_atomic(
            morning_evt.id,
            acknowledged_at=morning_evt.scheduled_at_utc + timedelta(minutes=10),
        )
        assert acked.status == ReminderStatus.ACKNOWLEDGED

        # Evening event goes past 45-min grace/retry deadline -> UNCONFIRMED
        escalated = worker.evaluate_overdue_events(
            "pat-1",
            now_utc=evening_evt.scheduled_at_utc + timedelta(minutes=50),
        )
        assert len(escalated) == 1
        assert escalated[0].id == evening_evt.id
        assert escalated[0].status == ReminderStatus.UNCONFIRMED

        # First sync while offline fails gracefully & keeps outbox items for retry
        res_offline = worker.sync_pending()
        assert res_offline.failed == 3
        assert len(db.list_pending_outbox()) == 3

        # Reconnect -> outbox flushes once and clears pending queue
        fail_mode = False
        res_online = worker.sync_pending()
        assert res_online.synced == 3
        assert db.list_pending_outbox() == []
        assert len(synced_batches) == 1
    finally:
        db.close()
