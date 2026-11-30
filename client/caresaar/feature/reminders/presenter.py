"""Accessible visual and spoken reminder experience presenter."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from caresaar.audio.playback.player import (
    OfflineReminderAudioManager,
    PlaybackOutcome,
    PlaybackSource,
)
from caresaar.core.time.clock import utc_now
from caresaar.data.local.database import LocalDatabase
from caresaar.domain.model.models import ReminderEvent
from caresaar.scheduling.receiver.reminder_receiver import DueReminderDisplay, ReminderReceiver


@dataclass(frozen=True)
class ReminderCardView:
    event_id: str
    medicine_name: str
    strength_and_form: str
    scheduled_time_label: str
    instruction_text: str
    status: str
    verified_image_path: Path | None
    image_badge: str
    announcement_text: str
    playback: PlaybackOutcome


class ReminderExperiencePresenter:
    """Drives the offline-capable reminder screen strictly from confirmed SQLite data."""

    def __init__(
        self,
        db: LocalDatabase,
        audio_manager: OfflineReminderAudioManager,
    ) -> None:
        self._db = db
        self._receiver = ReminderReceiver(db)
        self._audio = audio_manager
        self.current_card: ReminderCardView | None = None

    @staticmethod
    def build_announcement_text(display: DueReminderDisplay, language: str) -> str:
        details = " ".join(
            p for p in (display.medicine_name, display.strength, display.formulation) if p
        )
        time = display.scheduled_local_time[11:16]
        introduction = (
            f"{time} की याद दिलाई जा रही है।"
            if language.startswith("hi")
            else f"Reminder scheduled for {time}."
        )
        return " ".join(
            part
            for part in (
                introduction,
                f"{details}.",
                display.dose_instruction,
                display.food_instruction,
            )
            if part
        )

    def open_due_reminder(
        self,
        event_id: str,
        *,
        language: str = "en",
        autoplay: bool = True,
    ) -> ReminderCardView | None:
        display = self._receiver.load_due_reminder(event_id)
        if display is None:
            self.current_card = None
            return None

        # Only show image if a local verified/reviewed asset exists; otherwise neutral icon
        verified_path: Path | None = None
        if display.image_path and Path(display.image_path).is_file():
            verified_path = Path(display.image_path)

        announcement = self.build_announcement_text(display, language)
        hh_mm = (
            display.scheduled_local_time[11:16]
            if len(display.scheduled_local_time) >= 16
            else display.scheduled_local_time
        )
        if autoplay:
            playback = self._audio.play_reminder_offline(
                schedule_id=display.schedule_id,
                schedule_version=display.schedule_version,
                local_time=hh_mm,
                language=language,
                fallback_text=announcement,
            )
        else:
            playback = PlaybackOutcome(
                played=False,
                source=PlaybackSource.UNAVAILABLE,
                detail="Tap Speak to hear reminder announcement.",
            )

        strength_form = " · ".join(p for p in (display.strength, display.formulation) if p)
        instruction = " · ".join(
            p for p in (display.dose_instruction, display.food_instruction) if p
        )
        card = ReminderCardView(
            event_id=display.event_id,
            medicine_name=display.medicine_name,
            strength_and_form=strength_form or "Confirmed medication",
            scheduled_time_label=hh_mm,
            instruction_text=instruction or "As confirmed in your routine",
            status=display.status,
            verified_image_path=verified_path,
            image_badge=display.image_match_status if verified_path else "NEUTRAL_ICON",
            announcement_text=announcement,
            playback=playback,
        )
        self.current_card = card
        return card

    def mark_medicine_taken(self, event_id: str, at_utc: datetime | None = None) -> ReminderEvent:
        result = self._db.acknowledge_reminder_atomic(event_id, acknowledged_at=at_utc)
        self._audio.release()
        return result

    def snooze(
        self,
        event_id: str,
        minutes: int = 15,
        now_utc: datetime | None = None,
    ) -> ReminderEvent:
        ts = now_utc or utc_now()
        result = self._db.snooze_reminder_atomic(
            event_id=event_id,
            snooze_until_utc=ts + timedelta(minutes=minutes),
            now_utc=ts,
        )
        self._audio.release()
        return result
