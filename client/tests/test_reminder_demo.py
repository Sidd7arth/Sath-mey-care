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
