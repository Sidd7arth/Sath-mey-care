"""Verify the DEMO approval gate and offline occurrence in file-backed SQLite."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from sqlite3 import connect

import pytest

from caresaar.feature.reminders.demo import (
    INSTRUCTIONS,
    MEDICINE_NAME,
    PATIENT_ID,
    DemoReminder,
    demo_enabled,
    draft_due_time,
)
from caresaar.scheduling.alarm.scheduler import AlarmSpec, InMemoryAlarmBackend


def test_demo_requires_exact_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLET_ASSETS_DIR", str(tmp_path))
    assert not demo_enabled()
    marker = tmp_path / "reminder-demo.txt"
    marker.write_text("production\n")
    assert not demo_enabled()
    marker.write_text("DEMO\n")
    assert demo_enabled()


def test_approved_demo_occurrence_persists_before_duplicate_registration(tmp_path: Path) -> None:
    now = datetime(2026, 11, 30, 18, 28, 18, tzinfo=UTC)
    due = draft_due_time(now)
    assert due.isoformat() == "2026-12-01T00:01:00+05:30"

    demo = DemoReminder(tmp_path)
    alarms = InMemoryAlarmBackend()
    try:
        assert demo.active_schedule_count() == 0
        assert demo.occurrence() is None
        assert not alarms.registered
        assert demo.open_due(demo.draft_id(due), due) is None
        with pytest.raises(ValueError, match="draft time has passed"):
            demo.approve(due, due)
        assert demo.active_schedule_count() == 0

        event = demo.approve(due, now)
        assert event.id == demo.draft_id(due)
        assert event.scheduled_at_utc.isoformat() == "2026-11-30T18:31:00+00:00"
        assert demo.approve(due, now).id == event.id
    finally:
        demo.close()

    with connect(demo.database_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM medication_schedules WHERE patient_id = ? AND is_active = 1",
            (PATIENT_ID,),
        ).fetchone() == (1,)
        assert connection.execute("SELECT id FROM reminder_events").fetchall() == [(event.id,)]

    demo = DemoReminder(tmp_path)
    try:
        stored = demo.occurrence()
        assert stored is not None
        assert stored.id == event.id
        assert not alarms.registered
        spec = AlarmSpec.from_occurrence(stored)
        alarms.schedule_exact(spec)
        alarms.schedule_exact(spec)
        assert list(alarms.registered) == [stored.id]

        assert demo.open_due(stored.id, due - timedelta(seconds=1)) is None
        assert demo.open_due("different-id", due) is None
        card = demo.open_due(stored.id, due)
        assert card is not None
        assert card.event_id == event.id
        assert card.medicine_name == MEDICINE_NAME
        assert card.instruction_text == INSTRUCTIONS
        assert card.scheduled_time_label == "00:01"
        assert not card.playback.played
    finally:
        demo.close()


def test_snooze_reopen_then_acknowledge_same_occurrence(tmp_path: Path) -> None:
    from contextlib import closing

    from caresaar.data.local.database import LocalDatabase
    from caresaar.domain.model.models import ReminderStatus
    from caresaar.scheduling.alarm.scheduler import LocalAlarmCoordinator

    now = datetime(2026, 11, 30, 9, 10, tzinfo=UTC)
    due = draft_due_time(now)
    alarms = InMemoryAlarmBackend()
    with closing(DemoReminder(tmp_path)) as demo:
        event = demo.approve(due, now)
        assert demo.claim_announcement(event)
        assert not demo.claim_announcement(event)
        snoozed = demo.snooze(event.id, due)
        target = due + timedelta(minutes=1)
        assert snoozed.snoozed_until_utc == target
        assert demo.snooze(event.id, due + timedelta(seconds=1)) == snoozed

    with closing(DemoReminder(tmp_path)) as demo:
        assert demo.occurrence() == snoozed
        assert demo.open_due(event.id, target - timedelta(microseconds=1)) is None
        card = demo.open_due(event.id, target)
        assert card and card.instruction_text == INSTRUCTIONS
        assert INSTRUCTIONS in card.announcement_text
        assert demo.claim_announcement(snoozed)
        assert not demo.claim_announcement(snoozed)
        with closing(LocalDatabase(demo.database_path)) as db:
            coordinator = LocalAlarmCoordinator(db, alarms)
            coordinator.schedule_for_patient(PATIENT_ID, from_utc=now)
            coordinator.restore_after_reboot(PATIENT_ID)
            assert list(alarms.registered) == [event.id]
            assert alarms.registered[event.id].trigger_at_utc == target

        ack = demo.acknowledge(event.id, target)
        assert demo.acknowledge(event.id, target + timedelta(seconds=1)) == ack
        assert ack.status == ReminderStatus.ACKNOWLEDGED
        alarms.cancel(event.id)

    with closing(DemoReminder(tmp_path)) as demo, closing(LocalDatabase(demo.database_path)) as db:
        assert demo.occurrence() == ack
        assert demo.open_due(event.id, target + timedelta(days=1)) is None
        assert not demo.claim_announcement(ack)
        LocalAlarmCoordinator(db, alarms).schedule_for_patient(PATIENT_ID, from_utc=now)
        assert not alarms.registered
        assert len(db.list_pending_outbox()) == 2


def test_failed_outbox_insert_rolls_back_both_actions(tmp_path: Path) -> None:
    from contextlib import closing
    from sqlite3 import IntegrityError

    now = datetime(2026, 11, 30, 9, 10, tzinfo=UTC)
    with closing(DemoReminder(tmp_path)) as demo:
        event = demo.approve(draft_due_time(now), now)
        with connect(demo.database_path) as connection:
            connection.execute(
                "CREATE TRIGGER fail_outbox BEFORE INSERT ON sync_outbox "
                "BEGIN SELECT RAISE(ABORT, 'outbox full'); END"
            )
        for action in (demo.snooze, demo.acknowledge):
            with pytest.raises(IntegrityError, match="outbox full"):
                action(event.id, event.scheduled_at_utc)
            assert demo.occurrence() == event


def test_android_reconcile_retries_saved_snooze_once(tmp_path: Path) -> None:
    import asyncio
    from contextlib import closing
    from unittest.mock import AsyncMock, call

    from caresaar.scheduling.alarm.android import AndroidAlarmService, AndroidAlarmStatus

    now = datetime(2026, 11, 30, 9, 10, tzinfo=UTC)
    due = draft_due_time(now)
    with closing(DemoReminder(tmp_path)) as demo:
        event = demo.approve(due, now)
        snoozed = demo.snooze(event.id, due)
        path = demo.database_path
    spec = AlarmSpec.from_occurrence(snoozed)
    bridge = AsyncMock(spec=AndroidAlarmService)
    stale = AndroidAlarmStatus("ready", True, True, "exact", None, int(due.timestamp() * 1000))
    replaced = AndroidAlarmStatus(
        "ready", True, True, "exact", None, int(spec.trigger_at_utc.timestamp() * 1000)
    )
    bridge.status.side_effect = [stale, stale, replaced]
    bridge.register.side_effect = [RuntimeError("interrupted"), "exact"]
    with pytest.raises(RuntimeError, match="interrupted"):
        asyncio.run(AndroidAlarmService.reconcile(bridge, snoozed, path, due))
    with closing(DemoReminder(tmp_path)) as demo:
        stored = demo.occurrence()
        assert stored == snoozed
        for _ in range(2):
            asyncio.run(AndroidAlarmService.reconcile(bridge, stored, path, due))
        assert bridge.register.await_args_list == [call(spec, path), call(spec, path)]
        ack = demo.acknowledge(event.id, spec.trigger_at_utc)
        asyncio.run(AndroidAlarmService.reconcile(bridge, ack, path, spec.trigger_at_utc))
        bridge.cancel.assert_awaited_once_with(event.id)
        assert bridge.register.await_count == 2
