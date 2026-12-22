"""Audio retention cleanup job for expired consultation recordings."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import UTC, datetime

from caresaar_api.repositories.consultation_repo import BackendStateRepository
from caresaar_api.services.storage.audio_storage import PrivateAudioStorage

logger = logging.getLogger("caresaar_api.retention")
RETENTION_SWEEP_SECONDS = 15 * 60


def purge_expired_recordings(
    repo: BackendStateRepository,
    storage: PrivateAudioStorage,
    now_utc: datetime | None = None,
) -> int:
    """Delete expired private consultation audio files past retention_delete_at."""
    cutoff = now_utc or datetime.now(UTC)
    expired = repo.list_expired_audio_consultations(cutoff)
    deleted = 0
    for consultation_id, storage_key in expired:
        try:
            storage.delete_audio(storage_key)
        except OSError:
            logger.warning("Could not remove an expired recording")
            continue
        if repo.clear_consultation_audio_key(consultation_id, storage_key):
            deleted += 1
    return deleted


async def run_audio_retention(repo: BackendStateRepository, storage: PrivateAudioStorage) -> None:
    """Sweep at startup and retry periodically while the backend is running."""
    while True:
        try:
            purge_expired_recordings(repo, storage)
        except sqlite3.Error:
            logger.warning("Could not query recording retention state")
        await asyncio.sleep(RETENTION_SWEEP_SECONDS)
