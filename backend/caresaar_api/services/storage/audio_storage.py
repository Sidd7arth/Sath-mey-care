"""Private local audio object storage with explicit retention and deletion."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4


class PrivateAudioStorage:
    """Stores consultation recordings outside public roots with retention timestamps."""

    def __init__(self, root_dir: Path | None = None, retention_hours: int = 24) -> None:
        self.root_dir = root_dir or (Path.cwd() / ".caresaar_data" / "private_audio")
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.retention_hours = retention_hours

    def save_audio(self, consultation_id: str, extension: str, payload: bytes) -> tuple[str, datetime]:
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
        if not target.exists():
            raise FileNotFoundError(f"Audio file missing for key: {storage_key}")
        return target.read_bytes()

    def delete_audio(self, storage_key: str) -> bool:
        target = (self.root_dir / Path(storage_key).name).resolve()
        try:
            target.unlink()
        except FileNotFoundError:
            return False
        return True
