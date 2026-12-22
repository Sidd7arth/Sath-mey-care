"""Private local audio object storage with explicit retention and deletion."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

_RECORDING_FILENAME = re.compile(
    r"[0-9a-f-]{36}_[0-9a-f]{32}\.(wav|flac|mp3|ogg|webm)", re.IGNORECASE
)


class PrivateAudioStorage:
    """Stores consultation recordings outside public roots with retention timestamps."""

    def __init__(self, root_dir: Path | None = None, retention_hours: int = 24) -> None:
        self.root_dir = root_dir or (Path.cwd() / ".caresaar_data" / "private_audio")
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.retention_hours = retention_hours

    def save_audio(
        self, consultation_id: str, extension: str, payload: bytes
    ) -> tuple[str, datetime]:
        safe_ext = extension if extension.startswith(".") else f".{extension}"
        key = f"{consultation_id}_{uuid4().hex}{safe_ext}"
        target = (self.root_dir / key).resolve()
        if target.parent != self.root_dir.resolve():
            raise ValueError("Invalid audio storage key.")
        target.write_bytes(payload)
        delete_at = datetime.now(UTC) + timedelta(hours=self.retention_hours)
        return key, delete_at

    def read_audio(self, storage_key: str) -> bytes:
        target = (self.root_dir / Path(storage_key).name).resolve()
        if target.parent != self.root_dir.resolve() or not target.is_file():
            raise FileNotFoundError("The recording is unavailable.")
        return target.read_bytes()

    def delete_audio(self, storage_key: str) -> bool:
        target = self.root_dir / Path(storage_key).name
        try:
            target.unlink()
        except FileNotFoundError:
            return False
        return True

    def expired_file_keys(self, now: datetime) -> Iterator[str]:
        """Find generated recording files old enough to be outside retention."""
        cutoff = (now - timedelta(hours=self.retention_hours)).timestamp()
        for path in self.root_dir.iterdir():
            if not _RECORDING_FILENAME.fullmatch(path.name):
                continue
            try:
                if path.lstat().st_mtime <= cutoff and path.is_file() and not path.is_symlink():
                    yield path.name
            except FileNotFoundError:
                continue
