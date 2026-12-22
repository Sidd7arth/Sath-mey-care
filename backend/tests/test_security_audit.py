"""Security audit tests: secret scanning, .env.example safety, and endpoint authorization."""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from caresaar_api.app import create_app
from caresaar_api.config.settings import Settings
from caresaar_api.jobs.retention import purge_expired_recordings
from caresaar_api.repositories.consultation_repo import BackendStateRepository
from caresaar_api.schemas.contracts import LanguageCode
from caresaar_api.services.storage.audio_storage import PrivateAudioStorage

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"sb_secret_[0-9A-Za-z\-_]{10,}"),
    re.compile(r"-----BEGIN PRIVATE KEY-----"),
    re.compile(r"EAAG[0-9A-Za-z]{20,}"),
)


def test_no_secrets_committed_in_source_or_env_example() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    scan_dirs = [
        repo_root / "backend" / "caresaar_api",
        repo_root / "client" / "caresaar",
        repo_root / "docs",
        repo_root / "supabase",
        repo_root / ".github",
    ]
    files_to_scan: list[Path] = [
        repo_root / ".env.example",
        repo_root / ".gitignore",
        repo_root / ".gitattributes",
        repo_root / "pyproject.toml",
        repo_root / "README.md",
        repo_root / "AGENTS.md",
    ]
    for folder in scan_dirs:
        if folder.exists():
            files_to_scan.extend(p for p in folder.rglob("*") if p.is_file())

    for path in files_to_scan:
        content = path.read_text(encoding="utf-8", errors="ignore")
        for pattern in _SECRET_PATTERNS:
            assert not pattern.search(content), f"Potential secret pattern found in {path}"


def test_all_patient_routes_reject_unauthenticated_and_cross_patient_access(tmp_path: Path) -> None:
    app = create_app(
        settings=Settings(app_env="development", auth_mode="dev_local"),
        repo=BackendStateRepository(tmp_path / "sec.db"),
        audio_storage=PrivateAudioStorage(tmp_path / "audio"),
    )
    client = TestClient(app)
    owner = {"Authorization": "Bearer dev:user-owner"}
    intruder = {"Authorization": "Bearer dev:user-intruder"}

    pid = client.post("/api/v1/patients", headers=owner, json={"display_name": "Ramesh"}).json()["id"]
    cid = client.post("/api/v1/consultations", headers=owner, json={"patient_id": pid}).json()["id"]

    # Unauthenticated calls fail with 401
    assert client.get(f"/api/v1/patients/{pid}/schedule").status_code == 401
    assert client.post("/api/v1/medications/search", json={"name": "Metformin"}).status_code == 401

    # Intruder calls fail with 403
    assert client.get(f"/api/v1/patients/{pid}/schedule", headers=intruder).status_code == 403
    assert client.get(f"/api/v1/patients/{pid}/caregiver", headers=intruder).status_code == 403
    assert client.get(f"/api/v1/patients/{pid}/notifications", headers=intruder).status_code == 403
    assert client.get(f"/api/v1/consultations/{cid}/transcript", headers=intruder).status_code == 403
    assert (
        client.patch(
            f"/api/v1/consultations/{cid}/transcript",
            headers=intruder,
            json={"transcript_text": "tampered"},
        ).status_code
        == 403
    )
    assert client.post(f"/api/v1/consultations/{cid}/extract", headers=intruder).status_code == 403


def test_gitignore_covers_secrets_audio_and_runtime_dbs() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    gitignore = (repo_root / ".gitignore").read_text(encoding="utf-8")
    for required in (
        ".env",
        "credentials.json",
        "*.db",
        ".caresaar/",
        ".caresaar_data/",
        ".venv/",
        "*.wav",
    ):
        assert required in gitignore


def test_retention_cleanup_deletes_expired_audio(tmp_path: Path) -> None:
    repo = BackendStateRepository(tmp_path / "ret.db")
    storage = PrivateAudioStorage(tmp_path / "audio", retention_hours=1)
    pat = repo.create_patient("owner-1", "Ramesh", LanguageCode.EN, "Asia/Kolkata")
    consult = repo.create_consultation(pat.id, "owner-1", "en-IN")
    key, _ = storage.save_audio(consult.id, ".wav", b"RIFF0000WAVE")
    past = datetime.now(UTC) - timedelta(hours=2)
    repo.attach_audio(consult.id, "owner-1", key, "LINEAR16", 16000, 1.0, past)
    orphan_key, _ = storage.save_audio(consult.id, ".WAV", b"RIFF0000WAVE")
    orphan = storage.root_dir / orphan_key
    os.utime(orphan, (past.timestamp(), past.timestamp()))
    other = storage.root_dir / "unrelated.txt"
    other.touch()
    os.utime(other, (past.timestamp(), past.timestamp()))

    with TestClient(create_app(Settings(), repo=repo, audio_storage=storage)) as client:
        assert client.get("/health").status_code == 200
    assert not (tmp_path / "audio" / key).exists()
    assert not orphan.exists()
    assert other.is_file()
    assert repo.get_consultation_for_actor(consult.id, "owner-1").storage_key is None
    assert purge_expired_recordings(repo, storage) == 0
