"""Offline TTS audio cache, playback coordinator, and documented fallback."""

from __future__ import annotations

import base64
import binascii
import logging
from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Protocol

from caresaar.core.error.errors import ClientError
from caresaar.core.network.api_client import CaresaarApiClient
from caresaar.data.local.database import LocalDatabase

logger = logging.getLogger("caresaar.audio.playback")


class PlaybackSource(str, Enum):
    CACHED_CLOUD_TTS = "cached_cloud_tts"
    SYSTEM_TTS_FALLBACK = "system_tts_fallback"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class PlaybackOutcome:
    played: bool
    source: PlaybackSource
    detail: str


class PlaybackInterrupted(Exception):
    """The open card or playback request was dismissed."""


class AudioPlaybackBackend(Protocol):
    def play_file(self, path: Path) -> None: ...
    def speak_system_tts(self, text: str, language: str) -> bool: ...
    def stop_and_release(self) -> None: ...


class OfflineReminderAudioManager:
    """Downloads/caches Google TTS clips ahead of time and plays offline at due time."""

    def __init__(
        self,
        db: LocalDatabase,
        cache_dir: Path,
        playback_backend: AudioPlaybackBackend | None = None,
    ) -> None:
        self._db = db
        self._cache_dir = cache_dir
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._backend = playback_backend

    @staticmethod
    def cache_key(schedule_id: str, schedule_version: int, local_time: str, language: str) -> str:
        lang = "hi-IN" if language.startswith("hi") else "en-IN"
        return f"tts:{schedule_id}:v{schedule_version}:{local_time}:{lang}"

    def prefetch_schedule_audio(
        self,
        api: CaresaarApiClient,
        *,
        schedule_id: str,
        local_time: str,
        language: str,
        schedule_version: int | None = None,
        remote_id: str | None = None,
        expected_text: str | None = None,
    ) -> Path | None:
        """Fetch and cache TTS audio when online; returns local path if available."""
        lang_code = "hi-IN" if language.startswith("hi") else "en-IN"
        try:
            tts = api.synthesize_schedule_tts(
                schedule_id=remote_id or schedule_id,
                local_time=local_time,
                language=lang_code,
            )
        except (ClientError, ValueError):
            return None
        if not tts.available:
            return None
        if (
            not tts.audio_base64
            or tts.audio_encoding != "MP3"
            or tts.schedule_id != (remote_id or schedule_id)
            or tts.language_code != lang_code
            or (
                schedule_version is not None
                and (tts.schedule_version != schedule_version or tts.local_time != local_time)
            )
            or (expected_text is not None and tts.announcement_text != expected_text)
        ):
            return None

        key = self.cache_key(schedule_id, tts.schedule_version, local_time, lang_code)
        try:
            audio = base64.b64decode(tts.audio_base64, validate=True)
        except (binascii.Error, ValueError):
            return None
        if not audio:
            return None
        target = self._cache_dir / (sha256(audio).hexdigest() + ".mp3")
        with NamedTemporaryFile(dir=self._cache_dir, delete=False) as tmp:
            temp_path = Path(tmp.name)
        try:
            temp_path.write_bytes(audio)
            temp_path.replace(target)
            self._db.save_cached_media(
                cache_key=key,
                media_type="tts_audio",
                phrase_hash=tts.phrase_hash,
                local_path=str(target),
                schedule_version=tts.schedule_version,
            )
        finally:
            temp_path.unlink(missing_ok=True)
        return target

    def cached_path(
        self, schedule_id: str, version: int, local_time: str, language: str
    ) -> Path | None:
        key = self.cache_key(schedule_id, version, local_time, language)
        stored = self._db.get_cached_media_path(key)
        return Path(stored) if stored and Path(stored).is_file() else None

    def play_reminder_offline(
        self,
        *,
        schedule_id: str,
        schedule_version: int,
        local_time: str,
        language: str,
        fallback_text: str,
    ) -> PlaybackOutcome:
        """Play cached Cloud TTS audio without network; fall back cleanly to system TTS or visual-only."""
        cached_path = self.cached_path(schedule_id, schedule_version, local_time, language)

        if cached_path is not None and self._backend is not None:
            try:
                self._backend.play_file(cached_path)
                return PlaybackOutcome(
                    played=True,
                    source=PlaybackSource.CACHED_CLOUD_TTS,
                    detail="Played cached Google Cloud speech.",
                )
            except PlaybackInterrupted:
                return PlaybackOutcome(False, PlaybackSource.UNAVAILABLE, "Playback stopped.")
            except (OSError, RuntimeError) as exc:
                logger.warning("Cached audio playback error: %s", type(exc).__name__)
                self.release()

        if self._backend is not None:
            try:
                if self._backend.speak_system_tts(fallback_text, language):
                    return PlaybackOutcome(
                        played=True,
                        source=PlaybackSource.SYSTEM_TTS_FALLBACK,
                        detail="Played using the Android system voice.",
                    )
            except PlaybackInterrupted:
                return PlaybackOutcome(False, PlaybackSource.UNAVAILABLE, "Playback stopped.")
            except (OSError, RuntimeError) as exc:
                logger.warning("System TTS fallback error: %s", type(exc).__name__)
                self.release()

        return PlaybackOutcome(
            played=False,
            source=PlaybackSource.UNAVAILABLE,
            detail="Voice unavailable. You can still use this reminder.",
        )

    def release(self) -> None:
        if self._backend is not None:
            try:
                self._backend.stop_and_release()
            except (OSError, RuntimeError) as exc:
                logger.warning("Audio player release warning: %s", type(exc).__name__)
