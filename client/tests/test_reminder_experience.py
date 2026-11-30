"""Tests for offline TTS audio caching, fallback playback, and reminder card actions."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from pathlib import Path

import httpx

from caresaar.audio.playback.player import OfflineReminderAudioManager, PlaybackSource
from caresaar.core.network.api_client import CaresaarApiClient
from caresaar.data.local.database import LocalDatabase
from caresaar.domain.model.models import (
    ConfirmedMedication,
    MedicationSchedule,
    PatientProfile,
    ReminderEvent,
    ReminderStatus,
)
from caresaar.feature.reminders.presenter import ReminderExperiencePresenter


class FakePlaybackBackend:
    def __init__(self, system_tts_ok: bool = True) -> None:
        self.played_files: list[Path] = []
        self.spoken_texts: list[str] = []
        self.released = False
        self.system_tts_ok = system_tts_ok

    def play_file(self, path: Path) -> None:
        self.played_files.append(path)

    def speak_system_tts(self, text: str, language: str) -> bool:
        if not self.system_tts_ok:
            return False
        self.spoken_texts.append(text)
        return True

    def stop_and_release(self) -> None:
        self.released = True


def _seed_event(db: LocalDatabase) -> None:
    db.upsert_patient(PatientProfile(id="pat-1", display_name="Ramesh"))
    db.save_confirmed_medication_and_schedule(
        ConfirmedMedication(
            id="med-1",
            patient_id="pat-1",
            prescription_id="rx-1",
            name="Metformin",
            strength="500 mg",
            formulation="tablet",
            dose_instruction="1 tablet",
            source_quote="night",
        ),
        MedicationSchedule(
            id="sched-1",
            medication_id="med-1",
            patient_id="pat-1",
            frequency="once_daily",
            local_times=("20:30",),
            food_instruction="after_food",
            timezone="Asia/Kolkata",
            schedule_version=1,
        ),
    )
    db.upsert_reminder_event(
        ReminderEvent(
            id="evt-1",
            patient_id="pat-1",
            schedule_id="sched-1",
            scheduled_at_utc=datetime(2026, 11, 30, 15, 0, tzinfo=UTC),
            scheduled_local_time="2026-11-30T20:30:00+05:30",
            status=ReminderStatus.PENDING,
            idempotency_key="sched-1:2026-11-30T20:30:v1",
        )
    )


def test_offline_cached_tts_playback_and_ack(tmp_path: Path) -> None:
    def tts_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "schedule_id": "sched-1",
                "schedule_version": 1,
                "phrase_hash": "abc123",
                "announcement_text": "कृपया Metformin लें।",
                "language_code": "hi-IN",
                "voice_name": "hi-IN-Standard-A",
                "audio_encoding": "MP3",
                "audio_base64": base64.b64encode(b"MP3DATA").decode("ascii"),
                "available": True,
            },
        )

    db = LocalDatabase(":memory:")
    try:
        _seed_event(db)
        backend = FakePlaybackBackend()
        audio_mgr = OfflineReminderAudioManager(db, tmp_path / "tts_cache", playback_backend=backend)
        api = CaresaarApiClient(transport=httpx.MockTransport(tts_handler))

        cached = audio_mgr.prefetch_schedule_audio(
            api,
            schedule_id="sched-1",
            local_time="20:30",
            language="hi-IN",
        )
        assert cached is not None and cached.exists()

        # Open reminder completely offline (no API passed to presenter)
        presenter = ReminderExperiencePresenter(db, audio_mgr)
        card = presenter.open_due_reminder("evt-1", language="hi", autoplay=True)
        assert card is not None
        assert card.playback.played is True
        assert card.playback.source == PlaybackSource.CACHED_CLOUD_TTS
        assert card.image_badge == "NEUTRAL_ICON"
        assert len(backend.played_files) == 1

        acked = presenter.mark_medicine_taken("evt-1")
        assert acked.status == ReminderStatus.ACKNOWLEDGED
        assert backend.released is True
    finally:
        db.close()


def test_system_tts_and_visual_only_fallbacks(tmp_path: Path) -> None:
    db = LocalDatabase(":memory:")
    try:
        _seed_event(db)
        backend_ok = FakePlaybackBackend(system_tts_ok=True)
        presenter_ok = ReminderExperiencePresenter(
            db,
            OfflineReminderAudioManager(db, tmp_path / "c1", playback_backend=backend_ok),
        )
        card_fb = presenter_ok.open_due_reminder("evt-1", language="en", autoplay=True)
        assert card_fb is not None
        assert card_fb.playback.source == PlaybackSource.SYSTEM_TTS_FALLBACK

        backend_none = FakePlaybackBackend(system_tts_ok=False)
        presenter_none = ReminderExperiencePresenter(
            db,
            OfflineReminderAudioManager(db, tmp_path / "c2", playback_backend=backend_none),
        )
        card_vis = presenter_none.open_due_reminder("evt-1", language="en", autoplay=True)
        assert card_vis is not None
        assert card_vis.playback.played is False
        assert card_vis.playback.source == PlaybackSource.UNAVAILABLE
        assert card_vis.medicine_name == "Metformin"
    finally:
        db.close()


def test_demo_prefetch_rejects_wrong_clip_and_keeps_cached_audio(tmp_path: Path) -> None:
    from contextlib import closing

    from caresaar.feature.reminders.demo import TTS_FIXTURE_UUID, DemoReminder, draft_due_time

    now = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
    due = draft_due_time(now)
    hh_mm = due.strftime("%H:%M")
    response = {
        "schedule_id": TTS_FIXTURE_UUID,
        "schedule_version": 1,
        "local_time": hh_mm,
        "announcement_text": f"Reminder for DEMO at {hh_mm}. DEMO Medicine. Practice reminder only. No medicine is needed.",
        "audio_encoding": "MP3",
        "language_code": "en-IN",
        "voice_name": "fixture",
        "available": True,
        "phrase_hash": "fixture",
        "audio_base64": "Y2xpcA==",
    }
    backend = FakePlaybackBackend()
    with closing(DemoReminder(tmp_path, backend)) as demo:
        event = demo.approve(due, now)

        def api(**changes: object) -> CaresaarApiClient:
            def handle(request: httpx.Request) -> httpx.Response:
                assert request.url.path == f"/api/v1/schedules/{TTS_FIXTURE_UUID}/tts"
                return httpx.Response(200, json={**response, **changes})

            return CaresaarApiClient(transport=httpx.MockTransport(handle))

        saved = demo.prepare_speech(api())
        assert saved and saved.read_bytes() == b"clip"
        for changes in [
            {"schedule_id": "wrong"},
            {"schedule_version": 2},
            {"local_time": "00:00"},
            {"language_code": "hi-IN"},
            {"announcement_text": "Please take DEMO Medicine."},
            {"available": False},
            {"audio_base64": "broken base64"},
        ]:
            assert demo.prepare_speech(api(**changes)) is None
        card = demo.open_due(event.id, due)
        assert card and card.playback.source == PlaybackSource.CACHED_CLOUD_TTS
        assert backend.played_files == [saved]
