"""Backend SQLite state store for patients, consultations, prescriptions, and audit logs."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status

from caresaar_api.schemas.consultations import TranscriptSummary
from caresaar_api.schemas.contracts import (
    CaregiverCreate,
    EscalationStatus,
    ExtractionPayload,
    LanguageCode,
    PrescriptionConfirmRequest,
    PrescriptionStatus,
    ReminderEventSyncItem,
    ReminderStatus,
    ReviewStatus,
    TranscriptionStatus,
)
from caresaar_api.schemas.reminders import DemoBinding


@dataclass(frozen=True)
class PatientRecord:
    id: str
    owner_user_id: str
    display_name: str
    preferred_language: LanguageCode
    timezone: str
    created_at: datetime


@dataclass(frozen=True)
class ConsultationRecord:
    id: str
    patient_id: str
    language_hint: str
    storage_key: str | None
    audio_encoding: str | None
    audio_sample_rate_hz: int | None
    audio_duration_seconds: float | None
    transcript_text: str | None
    original_transcript_text: str | None
    detected_language: str | None
    transcription_status: TranscriptionStatus
    edited_by_user: bool
    error_code: str | None
    error_message: str | None
    recorded_at: datetime | None
    retention_delete_at: datetime | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class PrescriptionExtractionRecord:
    prescription_id: str
    consultation_id: str
    patient_id: str
    status: PrescriptionStatus
    provider_name: str
    model_name: str
    schema_version: str
    payload: ExtractionPayload
    medication_ids: tuple[str, ...]
    confirmed_by: str | None
    confirmed_at: datetime | None
    updated_at: datetime


@dataclass(frozen=True)
class ConfirmedScheduleRecord:
    id: str
    medication_id: str
    patient_id: str
    prescription_id: str
    name: str
    strength: str | None
    formulation: str | None
    dose_instruction: str | None
    frequency: str
    local_times: tuple[str, ...]
    food_instruction: str | None
    start_date: date | None
    end_date: date | None
    timezone: str
    is_active: bool
    schedule_version: int
    confirmed_at: datetime


@dataclass(frozen=True)
class AuditEventRecord:
    id: str
    patient_id: str
    actor_id: str
    entity_type: str
    entity_id: str
    action: str
    before_data: dict[str, Any] | None
    after_data: dict[str, Any] | None
    created_at: datetime


@dataclass(frozen=True)
class ReminderEventRecord:
    id: str
    patient_id: str
    schedule_id: str
    scheduled_at_utc: datetime
    scheduled_local_time: str
    status: ReminderStatus
    acknowledged_at: datetime | None
    snoozed_until: datetime | None
    unconfirmed_at: datetime | None
    escalation_status: EscalationStatus
    idempotency_key: str
    updated_at: datetime


@dataclass(frozen=True)
class CaregiverRecord:
    id: str
    patient_id: str
    display_name: str
    phone_e164: str
    is_primary: bool
    whatsapp_opt_in_at: datetime | None
    created_at: datetime


@dataclass(frozen=True)
class NotificationAttemptRecord:
    mocked: bool
    id: str
    reminder_event_id: str
    channel: str
    provider_message_id: str | None
    request_status: str
    delivery_status: str | None
    attempted_at: datetime
    error_code: str | None
    idempotency_key: str


_BACKEND_SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS patients (
    id TEXT PRIMARY KEY,
    owner_user_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    preferred_language TEXT NOT NULL,
    timezone TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_patients_owner ON patients(owner_user_id, created_at, id);

CREATE TABLE IF NOT EXISTS caregivers (
    id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    caregiver_user_id TEXT,
    display_name TEXT NOT NULL,
    phone_e164 TEXT NOT NULL,
    is_primary INTEGER NOT NULL DEFAULT 1,
    whatsapp_opt_in_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS consultations (
    id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    language_hint TEXT NOT NULL,
    storage_key TEXT,
    audio_encoding TEXT,
    audio_sample_rate_hz INTEGER,
    audio_duration_seconds REAL,
    transcript_text TEXT,
    original_transcript_text TEXT,
    detected_language TEXT,
    transcription_status TEXT NOT NULL,
    edited_by_user INTEGER NOT NULL DEFAULT 0,
    error_code TEXT,
    error_message TEXT,
    recorded_at TEXT,
    retention_delete_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS consultation_original_transcripts (
    consultation_id TEXT PRIMARY KEY REFERENCES consultations(id) ON DELETE CASCADE,
    transcript_text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_consultations_patient_recorded ON consultations(patient_id, recorded_at);

CREATE TABLE IF NOT EXISTS prescriptions (
    id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    consultation_id TEXT NOT NULL REFERENCES consultations(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    provider_name TEXT NOT NULL DEFAULT '',
    model_name TEXT NOT NULL DEFAULT '',
    schema_version TEXT NOT NULL DEFAULT '1.0',
    extraction_json TEXT,
    confirmed_by TEXT,
    confirmed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS medications (
    id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    prescription_id TEXT NOT NULL REFERENCES prescriptions(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    brand_name TEXT,
    generic_name TEXT,
    strength TEXT,
    formulation TEXT,
    dose_instruction TEXT,
    source_quote TEXT NOT NULL DEFAULT '',
    extraction_confidence REAL,
    review_status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS medication_schedules (
    id TEXT PRIMARY KEY,
    medication_id TEXT NOT NULL REFERENCES medications(id) ON DELETE CASCADE,
    patient_id TEXT NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    prescription_id TEXT NOT NULL REFERENCES prescriptions(id) ON DELETE CASCADE,
    frequency TEXT NOT NULL,
    local_times_json TEXT NOT NULL,
    food_instruction TEXT,
    start_date TEXT,
    end_date TEXT,
    timezone TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 0,
    confirmed_at TEXT,
    schedule_version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    actor_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    action TEXT NOT NULL,
    before_json TEXT,
    after_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reminder_events (
    id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    schedule_id TEXT NOT NULL REFERENCES medication_schedules(id) ON DELETE CASCADE,
    scheduled_at_utc TEXT NOT NULL,
    scheduled_local_time TEXT NOT NULL,
    status TEXT NOT NULL,
    acknowledged_at TEXT,
    snoozed_until TEXT,
    unconfirmed_at TEXT,
    escalation_status TEXT NOT NULL DEFAULT 'NONE',
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notification_attempts (
    id TEXT PRIMARY KEY,
    reminder_event_id TEXT NOT NULL REFERENCES reminder_events(id) ON DELETE CASCADE,
    channel TEXT NOT NULL,
    provider_message_id TEXT,
    request_status TEXT NOT NULL,
    delivery_status TEXT,
    attempted_at TEXT NOT NULL,
    error_code TEXT,
    idempotency_key TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS cloud_sync_queue (
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    retry_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (entity_type, entity_id)
);

CREATE TRIGGER IF NOT EXISTS enqueue_cloud_schedule_insert AFTER INSERT ON medication_schedules
BEGIN
    INSERT INTO cloud_sync_queue (entity_type, entity_id) VALUES ('schedule', NEW.id)
    ON CONFLICT (entity_type, entity_id) DO UPDATE SET revision = revision + 1, retry_at = '';
END;
CREATE TRIGGER IF NOT EXISTS enqueue_cloud_schedule_update AFTER UPDATE ON medication_schedules
BEGIN
    INSERT INTO cloud_sync_queue (entity_type, entity_id) VALUES ('schedule', NEW.id)
    ON CONFLICT (entity_type, entity_id) DO UPDATE SET revision = revision + 1, retry_at = '';
END;
CREATE TRIGGER IF NOT EXISTS enqueue_cloud_reminder_insert AFTER INSERT ON reminder_events
BEGIN
    INSERT INTO cloud_sync_queue (entity_type, entity_id) VALUES ('reminder', NEW.id)
    ON CONFLICT (entity_type, entity_id) DO UPDATE SET revision = revision + 1, retry_at = '';
END;
CREATE TRIGGER IF NOT EXISTS enqueue_cloud_reminder_update AFTER UPDATE ON reminder_events
BEGIN
    INSERT INTO cloud_sync_queue (entity_type, entity_id) VALUES ('reminder', NEW.id)
    ON CONFLICT (entity_type, entity_id) DO UPDATE SET revision = revision + 1, retry_at = '';
END;
CREATE TRIGGER IF NOT EXISTS enqueue_cloud_attempt_insert AFTER INSERT ON notification_attempts
WHEN NEW.mocked = 0
BEGIN
    INSERT INTO cloud_sync_queue (entity_type, entity_id) VALUES ('reminder', NEW.reminder_event_id)
    ON CONFLICT (entity_type, entity_id) DO UPDATE SET revision = revision + 1, retry_at = '';
END;
CREATE TRIGGER IF NOT EXISTS enqueue_cloud_attempt_update AFTER UPDATE ON notification_attempts
WHEN NEW.mocked = 0
BEGIN
    INSERT INTO cloud_sync_queue (entity_type, entity_id) VALUES ('reminder', NEW.reminder_event_id)
    ON CONFLICT (entity_type, entity_id) DO UPDATE SET revision = revision + 1, retry_at = '';
END;
"""


def _iso_or_none(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


def _parse_dt_or_none(raw: str | None) -> datetime | None:
    return datetime.fromisoformat(raw) if raw else None


class BackendStateRepository:
    """Thread-safe SQLite repository enforcing patient/caregiver authorization boundaries."""

    def __init__(self, db_path: str | Path = ":memory:", *, reminder_clock: Callable[[], datetime] | None = None) -> None:
        self._reminder_clock = reminder_clock or (lambda: datetime.now(UTC))
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_BACKEND_SCHEMA)
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            columns = self._conn.execute("PRAGMA table_info(consultations)").fetchall()
            if not any(column["name"] == "original_transcript_text" for column in columns):
                self._conn.execute("ALTER TABLE consultations ADD COLUMN original_transcript_text TEXT")
            self._conn.execute(
                """
                UPDATE consultations SET original_transcript_text = COALESCE(
                    (SELECT transcript_text FROM consultation_original_transcripts
                     WHERE consultation_id = consultations.id),
                    CASE WHEN edited_by_user = 0 AND length(trim(transcript_text)) > 0
                        THEN transcript_text END
                ) WHERE original_transcript_text IS NULL
                """
            )
            if self._conn.execute("PRAGMA user_version").fetchone()[0] < 1:
                # Older registration code copied created_at into missing opt-in fields.
                self._conn.execute("UPDATE caregivers SET whatsapp_opt_in_at=NULL WHERE whatsapp_opt_in_at=created_at")
                self._conn.execute("PRAGMA user_version=1")
            if self._conn.execute("PRAGMA user_version").fetchone()[0] < 2:
                self._conn.execute("ALTER TABLE notification_attempts ADD COLUMN mocked INTEGER NOT NULL DEFAULT 0")
                self._conn.execute("PRAGMA user_version=2")
            if self._conn.execute("PRAGMA user_version").fetchone()[0] < 3:
                self._conn.execute("INSERT OR IGNORE INTO cloud_sync_queue (entity_type, entity_id) SELECT 'schedule', id FROM medication_schedules")
                self._conn.execute("INSERT OR IGNORE INTO cloud_sync_queue (entity_type, entity_id) SELECT 'reminder', id FROM reminder_events")
                self._conn.execute("PRAGMA user_version=3")

    def close(self) -> None:
        self._conn.close()

    def pending_cloud_sync(self, *, limit: int = 10) -> list[tuple[str, str, int]]:
        rows = self._conn.execute(
            """SELECT entity_type, entity_id, revision FROM cloud_sync_queue
               WHERE retry_at <= ? ORDER BY rowid LIMIT ?""",
            (datetime.now(UTC).isoformat(), limit),
        )
        return [(row["entity_type"], row["entity_id"], row["revision"]) for row in rows]

    def finish_cloud_sync(self, entity_type: str, entity_id: str, revision: int, *, synced: bool) -> None:
        with self._conn:
            key = (entity_type, entity_id, revision)
            if synced:
                self._conn.execute(
                    "DELETE FROM cloud_sync_queue WHERE entity_type = ? AND entity_id = ? AND revision = ?",
                    key,
                )
            else:
                self._conn.execute(
                    "UPDATE cloud_sync_queue SET retry_at = ? WHERE entity_type = ? AND entity_id = ? AND revision = ?",
                    ((datetime.now(UTC) + timedelta(minutes=1)).isoformat(), *key),
                )

    def cloud_sync_rows(self, entity_type: str, entity_id: str) -> dict[str, list[dict[str, Any]]]:
        """Project the approved routine in foreign-key order without raw recordings or transcripts."""
        reminder = self._conn.execute(
            "SELECT * FROM reminder_events WHERE id = ?", (entity_id,)
        ).fetchone() if entity_type == "reminder" else None
        if entity_type == "reminder" and reminder is None:
            return {}

        def rows(query: str, key: str) -> list[dict[str, Any]]:
            return [dict(row) for row in self._conn.execute(query, (key,))]

        schedule_id = reminder["schedule_id"] if reminder is not None else entity_id
        schedules = rows("""SELECT id, patient_id, medication_id, prescription_id, frequency,
            local_times_json, food_instruction, start_date, end_date, timezone, is_active,
            confirmed_at, schedule_version, created_at FROM medication_schedules WHERE id = ?""", schedule_id)
        if not schedules:
            return {}
        schedule = schedules[0]
        patients = rows("SELECT * FROM patients WHERE id = ?", schedule["patient_id"])
        try:
            UUID(patients[0]["owner_user_id"])
        except (ValueError, IndexError):
            # Development identities and synthetic DEMO records never leave SQLite.
            return {}
        prescriptions = rows("""SELECT id, patient_id, consultation_id, status, confirmed_at, created_at
            FROM prescriptions WHERE id = ?""", schedule.pop("prescription_id"))
        consultations = rows("""SELECT id, patient_id, transcription_status, detected_language, recorded_at, created_at
            FROM consultations WHERE id = ?""", prescriptions[0]["consultation_id"])
        meds = rows("""SELECT id, patient_id, prescription_id, name, strength, formulation,
            dose_instruction, source_quote, review_status, created_at FROM medications WHERE id = ?""", schedule["medication_id"])
        schedule["is_active"] = bool(schedule["is_active"])
        schedule["local_times"] = json.loads(schedule.pop("local_times_json"))
        snapshot = {
            "patients": patients, "consultations": consultations, "prescriptions": prescriptions,
            "medications": meds, "medication_schedules": schedules,
        }
        if reminder is not None:
            event = dict(reminder)
            event.pop("updated_at")
            snapshot["reminder_events"] = [event]
            snapshot["notification_attempts"] = rows("""SELECT id, reminder_event_id, channel,
                provider_message_id, request_status, delivery_status, attempted_at, error_code, idempotency_key
                FROM notification_attempts WHERE reminder_event_id = ? AND mocked = 0""", entity_id)
        return snapshot

    def create_patient(
        self,
        owner_user_id: str,
        display_name: str,
        preferred_language: LanguageCode,
        timezone_name: str,
        *,
        only_if_missing: bool = False,
    ) -> PatientRecord:
        patient_id = str(uuid4())
        now = datetime.now(UTC)
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO patients (id, owner_user_id, display_name, preferred_language, timezone, created_at)
                SELECT ?, ?, ?, ?, ?, ?
                WHERE ? = 0 OR NOT EXISTS (SELECT 1 FROM patients WHERE owner_user_id = ?)
                """,
                (
                    patient_id,
                    owner_user_id,
                    display_name,
                    preferred_language.value,
                    timezone_name,
                    now.isoformat(),
                    int(only_if_missing),
                    owner_user_id,
                ),
            )
            if cursor.rowcount == 0:
                existing = self.get_primary_patient(owner_user_id)
                if existing is None:
                    raise RuntimeError("Patient profile not found after setup.")
                return existing
        return PatientRecord(
            id=patient_id,
            owner_user_id=owner_user_id,
            display_name=display_name,
            preferred_language=preferred_language,
            timezone=timezone_name,
            created_at=now,
        )

    def get_primary_patient(self, owner_user_id: str) -> PatientRecord | None:
        row = self._conn.execute(
            "SELECT * FROM patients WHERE owner_user_id = ? ORDER BY created_at, id LIMIT 1",
            (owner_user_id,),
        ).fetchone()
        return self._row_to_patient(row) if row is not None else None

    def assert_patient_access(self, patient_id: str, actor_user_id: str) -> PatientRecord:
        row = self._conn.execute("SELECT * FROM patients WHERE id = ?", (patient_id,)).fetchone()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Patient record not found.",
            )
        if row["owner_user_id"] == actor_user_id:
            return self._row_to_patient(row)

        cg_row = self._conn.execute(
            "SELECT 1 FROM caregivers WHERE patient_id = ? AND caregiver_user_id = ?",
            (patient_id, actor_user_id),
        ).fetchone()
        if cg_row is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to access this patient record.",
            )
        return self._row_to_patient(row)

    def create_consultation(
        self,
        patient_id: str,
        actor_user_id: str,
        language_hint: str,
        recorded_at: datetime | None = None,
        request_id: UUID | None = None,
    ) -> ConsultationRecord:
        self.assert_patient_access(patient_id, actor_user_id)
        cid = str(request_id or uuid4())
        now = datetime.now(UTC)
        with self._conn:
            inserted = self._conn.execute(
                """
                INSERT INTO consultations (
                    id, patient_id, language_hint, transcription_status,
                    recorded_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO NOTHING
                """,
                (
                    cid,
                    patient_id,
                    language_hint,
                    TranscriptionStatus.PENDING.value,
                    (recorded_at or now).astimezone(UTC).isoformat(),
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
            row = self._conn.execute("SELECT * FROM consultations WHERE id = ?", (cid,)).fetchone()
            if not inserted.rowcount and (
                row["patient_id"] != patient_id or row["language_hint"] != language_hint
                or (recorded_at is not None and _parse_dt_or_none(row["recorded_at"]) != recorded_at)
            ):
                raise HTTPException(409, "The consultation request ID is already in use.")
        return self._row_to_consultation(row)

    def get_consultation_for_actor(
        self, consultation_id: str, actor_user_id: str
    ) -> ConsultationRecord:
        row = self._conn.execute(
            "SELECT * FROM consultations WHERE id = ?",
            (consultation_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Consultation not found.",
            )
        self.assert_patient_access(row["patient_id"], actor_user_id)
        return self._row_to_consultation(row)

    def list_transcripts_for_actor(
        self, patient_id: str, actor_user_id: str, *, limit: int, offset: int
    ) -> list[TranscriptSummary]:
        self.assert_patient_access(patient_id, actor_user_id)
        rows = self._conn.execute(
            """
            SELECT id AS consultation_id, COALESCE(recorded_at, created_at) AS recorded_at
            FROM consultations
            WHERE patient_id = ? AND transcription_status = 'SUCCEEDED'
                AND length(trim(transcript_text)) > 0
            ORDER BY recorded_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            (patient_id, limit, offset),
        ).fetchall()
        return [TranscriptSummary.model_validate(dict(row)) for row in rows]

    def attach_audio(
        self,
        consultation_id: str,
        actor_user_id: str,
        storage_key: str,
        encoding: str,
        sample_rate_hz: int | None,
        duration_seconds: float | None,
        retention_delete_at: datetime,
        expected_storage_key: str | None = None,
    ) -> ConsultationRecord:
        self.get_consultation_for_actor(consultation_id, actor_user_id)
        now = datetime.now(UTC)
        with self._conn:
            attached = self._conn.execute(
                """
                UPDATE consultations
                SET storage_key = ?, audio_encoding = ?, audio_sample_rate_hz = ?,
                    audio_duration_seconds = ?, retention_delete_at = ?, updated_at = ?
                WHERE id = ? AND storage_key IS ? AND transcription_status <> 'SUCCEEDED'
                """,
                (
                    storage_key,
                    encoding,
                    sample_rate_hz,
                    duration_seconds,
                    retention_delete_at.isoformat(),
                    now.isoformat(),
                    consultation_id,
                    expected_storage_key,
                ),
            )
            if attached.rowcount != 1:
                raise HTTPException(409, "The consultation changed. Reopen it before uploading audio.")
        return self.get_consultation_for_actor(consultation_id, actor_user_id)

    def save_transcription_outcome(
        self,
        consultation_id: str,
        actor_user_id: str,
        transcription_status: TranscriptionStatus,
        transcript_text: str | None,
        detected_language: str | None,
        error_code: str | None,
        error_message: str | None,
        expected_storage_key: str,
    ) -> ConsultationRecord:
        self.get_consultation_for_actor(consultation_id, actor_user_id)
        now = datetime.now(UTC)
        with self._conn:
            stored = self._conn.execute(
                """
                UPDATE consultations
                SET transcription_status = ?, transcript_text = ?, detected_language = ?,
                    original_transcript_text = COALESCE(original_transcript_text, ?),
                    edited_by_user = 0, error_code = ?, error_message = ?, updated_at = ?
                WHERE id = ? AND storage_key = ? AND edited_by_user = 0
                    AND transcription_status <> 'SUCCEEDED'
                """,
                (
                    transcription_status.value,
                    transcript_text,
                    detected_language,
                    transcript_text if transcription_status == TranscriptionStatus.SUCCEEDED else None,
                    error_code,
                    error_message,
                    now.isoformat(),
                    consultation_id,
                    expected_storage_key,
                ),
            )
            saved = self.get_consultation_for_actor(consultation_id, actor_user_id)
            if stored.rowcount == 0 and saved.transcription_status != TranscriptionStatus.SUCCEEDED:
                raise HTTPException(409, "The recording changed. Reopen it before transcribing.")
        return saved

    def update_corrected_transcript(
        self,
        consultation_id: str,
        actor_user_id: str,
        transcript_text: str,
    ) -> ConsultationRecord:
        now = datetime.now(UTC)
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            consultation = self.get_consultation_for_actor(consultation_id, actor_user_id)
            if consultation.transcript_text != transcript_text:
                self._conn.execute(
                    "DELETE FROM prescriptions WHERE consultation_id = ? AND status IN ('DRAFT', 'NEEDS_REVIEW')",
                    (consultation_id,),
                )
            self._conn.execute(
                """
                UPDATE consultations
                SET transcript_text = ?, edited_by_user = 1,
                    transcription_status = ?, error_code = NULL, error_message = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    transcript_text,
                    TranscriptionStatus.SUCCEEDED.value,
                    now.isoformat(),
                    consultation_id,
                ),
            )
        return self.get_consultation_for_actor(consultation_id, actor_user_id)

    def save_extraction_candidates(
        self,
        consultation_id: str,
        actor_user_id: str,
        source_transcript: str,
        provider_name: str,
        model_name: str,
        payload: ExtractionPayload,
    ) -> PrescriptionExtractionRecord:
        now = datetime.now(UTC)
        rx_status = (
            PrescriptionStatus.NEEDS_REVIEW
            if payload.medications
            else PrescriptionStatus.DRAFT
        )

        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            consult = self.get_consultation_for_actor(consultation_id, actor_user_id)
            if consult.transcript_text != source_transcript:
                raise HTTPException(409, "The transcript changed. Extract from the saved version again.")
            finalized = self._conn.execute(
                "SELECT 1 FROM prescriptions WHERE consultation_id = ? AND status = ?",
                (consultation_id, PrescriptionStatus.CONFIRMED.value),
            ).fetchone()
            if finalized:
                return self.get_extraction_for_consultation(consultation_id, actor_user_id)
            existing = self._conn.execute(
                """
                SELECT id FROM prescriptions
                WHERE consultation_id = ? AND status IN ('DRAFT', 'NEEDS_REVIEW')
                ORDER BY created_at DESC LIMIT 1
                """,
                (consultation_id,),
            ).fetchone()
            if existing is not None:
                prescription_id = str(existing["id"])
                self._conn.execute(
                    "DELETE FROM medications WHERE prescription_id = ?",
                    (prescription_id,),
                )
                self._conn.execute(
                    """
                    UPDATE prescriptions
                    SET status = ?, provider_name = ?, model_name = ?, schema_version = ?,
                        extraction_json = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        rx_status.value,
                        provider_name,
                        model_name,
                        payload.schema_version,
                        payload.model_dump_json(),
                        now.isoformat(),
                        prescription_id,
                    ),
                )
            else:
                prescription_id = str(uuid4())
                self._conn.execute(
                    """
                    INSERT INTO prescriptions (
                        id, patient_id, consultation_id, status, provider_name, model_name,
                        schema_version, extraction_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        prescription_id,
                        consult.patient_id,
                        consultation_id,
                        rx_status.value,
                        provider_name,
                        model_name,
                        payload.schema_version,
                        payload.model_dump_json(),
                        now.isoformat(),
                        now.isoformat(),
                    ),
                )

            for med in payload.medications:
                med_id = str(uuid4())
                self._conn.execute(
                    """
                    INSERT INTO medications (
                        id, patient_id, prescription_id, name, brand_name, generic_name,
                        strength, formulation, dose_instruction, source_quote,
                        extraction_confidence, review_status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        med_id,
                        consult.patient_id,
                        prescription_id,
                        med.name,
                        med.brand_name,
                        med.generic_name,
                        med.strength,
                        med.formulation,
                        med.dose_instruction,
                        " | ".join(med.source_quotes),
                        med.confidence,
                        ReviewStatus.NEEDS_REVIEW.value,
                        now.isoformat(),
                        now.isoformat(),
                    ),
                )
        return self.get_extraction_for_consultation(consultation_id, actor_user_id)

    def get_extraction_for_consultation(
        self,
        consultation_id: str,
        actor_user_id: str,
    ) -> PrescriptionExtractionRecord:
        self.get_consultation_for_actor(consultation_id, actor_user_id)
        rx_row = self._conn.execute(
            """
            SELECT * FROM prescriptions
            WHERE consultation_id = ?
            ORDER BY created_at DESC LIMIT 1
            """,
            (consultation_id,),
        ).fetchone()
        if rx_row is None or not rx_row["extraction_json"]:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No extraction available for this consultation yet.",
            )
        med_rows = self._conn.execute(
            "SELECT id FROM medications WHERE prescription_id = ? ORDER BY rowid",
            (rx_row["id"],),
        ).fetchall()
        payload = ExtractionPayload.model_validate_json(rx_row["extraction_json"])
        return PrescriptionExtractionRecord(
            prescription_id=rx_row["id"],
            consultation_id=rx_row["consultation_id"],
            patient_id=rx_row["patient_id"],
            status=PrescriptionStatus(rx_row["status"]),
            provider_name=rx_row["provider_name"],
            model_name=rx_row["model_name"],
            schema_version=rx_row["schema_version"],
            payload=payload,
            medication_ids=tuple(str(r["id"]) for r in med_rows),
            confirmed_by=rx_row["confirmed_by"],
            confirmed_at=_parse_dt_or_none(rx_row["confirmed_at"]),
            updated_at=datetime.fromisoformat(rx_row["updated_at"]),
        )

    def confirm_prescription(
        self,
        prescription_id: str,
        actor_user_id: str,
        body: PrescriptionConfirmRequest,
    ) -> tuple[PrescriptionStatus, datetime, list[ConfirmedScheduleRecord]]:
        rx_row = self._conn.execute(
            "SELECT * FROM prescriptions WHERE id = ?",
            (prescription_id,),
        ).fetchone()
        if rx_row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Prescription not found.",
            )
        patient_id = str(rx_row["patient_id"])
        self.assert_patient_access(patient_id, actor_user_id)

        current_status = PrescriptionStatus(rx_row["status"])
        if current_status == PrescriptionStatus.CONFIRMED and rx_row["confirmed_by"] == body.confirmed_by:
            schedules = [
                item for item in self.list_active_schedules_for_patient(patient_id, actor_user_id)
                if item.prescription_id == prescription_id
            ]
            schedules_by_medication = {item.medication_id: item for item in schedules}
            if len(schedules) == len(body.medications) and all(
                (saved := schedules_by_medication.get(str(reviewed.medication_id))) is not None
                and saved.schedule_version == 1
                and all(
                    getattr(saved, key) == value
                    for key, value in reviewed.model_dump(exclude={"medication_id", "local_times"}).items()
                )
                and saved.local_times == tuple(reviewed.local_times)
                for reviewed in body.medications
            ):
                return current_status, datetime.fromisoformat(rx_row["confirmed_at"]), schedules
        if current_status in (PrescriptionStatus.CONFIRMED, PrescriptionStatus.SUPERSEDED):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Prescription has already been finalized. Edit individual schedules instead.",
            )
        if current_status == PrescriptionStatus.REJECTED:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Rejected prescriptions cannot be confirmed.",
            )

        now = datetime.now(UTC)
        created_schedules: list[ConfirmedScheduleRecord] = []
        confirmed_med_ids: set[str] = set()

        with self._conn:
            claim = self._conn.execute(
                """
                UPDATE prescriptions
                SET status = ?, confirmed_by = ?, confirmed_at = ?, updated_at = ?
                WHERE id = ? AND status IN ('DRAFT', 'NEEDS_REVIEW')
                """,
                (
                    PrescriptionStatus.CONFIRMED.value,
                    body.confirmed_by,
                    now.isoformat(),
                    now.isoformat(),
                    prescription_id,
                ),
            )
            if claim.rowcount != 1:
                raise HTTPException(409, "This review changed. Reopen the prescription before continuing.")

            for item in body.medications:
                med_id = str(item.medication_id) if item.medication_id else str(uuid4())
                existing_med = self._conn.execute(
                    "SELECT id FROM medications WHERE id = ? AND prescription_id = ?",
                    (med_id, prescription_id),
                ).fetchone()
                if existing_med is not None:
                    self._conn.execute(
                        """
                        UPDATE medications
                        SET name = ?, strength = ?, formulation = ?, dose_instruction = ?,
                            review_status = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            item.name,
                            item.strength,
                            item.formulation,
                            item.dose_instruction,
                            ReviewStatus.CONFIRMED.value,
                            now.isoformat(),
                            med_id,
                        ),
                    )
                else:
                    if item.medication_id is not None:
                        raise HTTPException(
                            status_code=409,
                            detail="A medication candidate changed. Reload the prescription and review it again.",
                        )
                    self._conn.execute(
                        """
                        INSERT INTO medications (
                            id, patient_id, prescription_id, name, strength, formulation,
                            dose_instruction, source_quote, review_status, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            med_id,
                            patient_id,
                            prescription_id,
                            item.name,
                            item.strength,
                            item.formulation,
                            item.dose_instruction,
                            "Human-entered/edited during prescription confirmation",
                            ReviewStatus.CONFIRMED.value,
                            now.isoformat(),
                            now.isoformat(),
                        ),
                    )
                confirmed_med_ids.add(med_id)

                sched_id = str(uuid4())
                self._conn.execute(
                    """
                    INSERT INTO medication_schedules (
                        id, medication_id, patient_id, prescription_id, frequency,
                        local_times_json, food_instruction, start_date, end_date,
                        timezone, is_active, confirmed_at, schedule_version,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 1, ?, ?)
                    """,
                    (
                        sched_id,
                        med_id,
                        patient_id,
                        prescription_id,
                        item.frequency,
                        json.dumps(item.local_times),
                        item.food_instruction,
                        item.start_date.isoformat() if item.start_date else None,
                        item.end_date.isoformat() if item.end_date else None,
                        item.timezone,
                        now.isoformat(),
                        now.isoformat(),
                        now.isoformat(),
                    ),
                )
                created_schedules.append(
                    ConfirmedScheduleRecord(
                        id=sched_id,
                        medication_id=med_id,
                        patient_id=patient_id,
                        prescription_id=prescription_id,
                        name=item.name,
                        strength=item.strength,
                        formulation=item.formulation,
                        dose_instruction=item.dose_instruction,
                        frequency=item.frequency,
                        local_times=tuple(item.local_times),
                        food_instruction=item.food_instruction,
                        start_date=item.start_date,
                        end_date=item.end_date,
                        timezone=item.timezone,
                        is_active=True,
                        schedule_version=1,
                        confirmed_at=now,
                    )
                )

            all_meds = self._conn.execute(
                "SELECT id FROM medications WHERE prescription_id = ?",
                (prescription_id,),
            ).fetchall()
            for r in all_meds:
                if str(r["id"]) not in confirmed_med_ids:
                    self._conn.execute(
                        "UPDATE medications SET review_status = ?, updated_at = ? WHERE id = ?",
                        (ReviewStatus.REJECTED.value, now.isoformat(), r["id"]),
                    )

            self._insert_audit_event(
                patient_id=patient_id,
                actor_id=actor_user_id,
                entity_type="prescription",
                entity_id=prescription_id,
                action="prescription_confirmed",
                before_data={"status": current_status.value},
                after_data={
                    "status": PrescriptionStatus.CONFIRMED.value,
                    "confirmed_by": body.confirmed_by,
                    "schedule_ids": [s.id for s in created_schedules],
                },
                created_at=now,
            )

        return PrescriptionStatus.CONFIRMED, now, created_schedules

    def list_active_schedules_for_patient(
        self,
        patient_id: str,
        actor_user_id: str,
    ) -> list[ConfirmedScheduleRecord]:
        self.assert_patient_access(patient_id, actor_user_id)
        rows = self._conn.execute(
            """
            SELECT ms.*, m.name, m.strength, m.formulation, m.dose_instruction
            FROM medication_schedules ms
            JOIN medications m ON m.id = ms.medication_id
            WHERE ms.patient_id = ? AND ms.is_active = 1
            ORDER BY ms.created_at ASC
            """,
            (patient_id,),
        ).fetchall()
        return [
            ConfirmedScheduleRecord(
                id=r["id"],
                medication_id=r["medication_id"],
                patient_id=r["patient_id"],
                prescription_id=r["prescription_id"],
                name=r["name"],
                strength=r["strength"],
                formulation=r["formulation"],
                dose_instruction=r["dose_instruction"],
                frequency=r["frequency"],
                local_times=tuple(json.loads(r["local_times_json"])),
                food_instruction=r["food_instruction"],
                start_date=date.fromisoformat(r["start_date"]) if r["start_date"] else None,
                end_date=date.fromisoformat(r["end_date"]) if r["end_date"] else None,
                timezone=r["timezone"],
                is_active=bool(r["is_active"]),
                schedule_version=int(r["schedule_version"]),
                confirmed_at=datetime.fromisoformat(r["confirmed_at"]),
            )
            for r in rows
        ]

    def get_schedule_for_actor(
        self,
        schedule_id: str,
        actor_user_id: str,
    ) -> ConfirmedScheduleRecord:
        row = self._conn.execute(
            """
            SELECT ms.*, m.name, m.strength, m.formulation, m.dose_instruction
            FROM medication_schedules ms
            JOIN medications m ON m.id = ms.medication_id
            WHERE ms.id = ?
            """,
            (schedule_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Schedule not found.",
            )
        self.assert_patient_access(str(row["patient_id"]), actor_user_id)
        return ConfirmedScheduleRecord(
            id=row["id"],
            medication_id=row["medication_id"],
            patient_id=row["patient_id"],
            prescription_id=row["prescription_id"],
            name=row["name"],
            strength=row["strength"],
            formulation=row["formulation"],
            dose_instruction=row["dose_instruction"],
            frequency=row["frequency"],
            local_times=tuple(json.loads(row["local_times_json"])),
            food_instruction=row["food_instruction"],
            start_date=date.fromisoformat(row["start_date"]) if row["start_date"] else None,
            end_date=date.fromisoformat(row["end_date"]) if row["end_date"] else None,
            timezone=row["timezone"],
            is_active=bool(row["is_active"]),
            schedule_version=int(row["schedule_version"]),
            confirmed_at=datetime.fromisoformat(row["confirmed_at"]),
        )

    def update_confirmed_schedule(
        self,
        schedule_id: str,
        actor_user_id: str,
        frequency: str,
        local_times: list[str],
        food_instruction: str | None,
    ) -> ConfirmedScheduleRecord:
        row = self._conn.execute(
            """
            SELECT ms.*, m.name, m.strength, m.formulation, m.dose_instruction
            FROM medication_schedules ms
            JOIN medications m ON m.id = ms.medication_id
            WHERE ms.id = ?
            """,
            (schedule_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Schedule not found.",
            )
        patient_id = str(row["patient_id"])
        self.assert_patient_access(patient_id, actor_user_id)

        now = datetime.now(UTC)
        if food_instruction is None:
            food_instruction = row["food_instruction"]
        new_version = int(row["schedule_version"]) + 1
        before_data = {
            "frequency": row["frequency"],
            "local_times": json.loads(row["local_times_json"]),
            "food_instruction": row["food_instruction"],
            "schedule_version": int(row["schedule_version"]),
        }
        after_data = {
            "frequency": frequency,
            "local_times": local_times,
            "food_instruction": food_instruction,
            "schedule_version": new_version,
        }
        with self._conn:
            self._conn.execute(
                """
                UPDATE medication_schedules
                SET frequency = ?, local_times_json = ?, food_instruction = ?,
                    schedule_version = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    frequency,
                    json.dumps(local_times),
                    food_instruction,
                    new_version,
                    now.isoformat(),
                    schedule_id,
                ),
            )
            self._insert_audit_event(
                patient_id=patient_id,
                actor_id=actor_user_id,
                entity_type="medication_schedule",
                entity_id=schedule_id,
                action="schedule_edited",
                before_data=before_data,
                after_data=after_data,
                created_at=now,
            )

        return ConfirmedScheduleRecord(
            id=row["id"],
            medication_id=row["medication_id"],
            patient_id=patient_id,
            prescription_id=row["prescription_id"],
            name=row["name"],
            strength=row["strength"],
            formulation=row["formulation"],
            dose_instruction=row["dose_instruction"],
            frequency=frequency,
            local_times=tuple(local_times),
            food_instruction=food_instruction,
            start_date=date.fromisoformat(row["start_date"]) if row["start_date"] else None,
            end_date=date.fromisoformat(row["end_date"]) if row["end_date"] else None,
            timezone=row["timezone"],
            is_active=bool(row["is_active"]),
            schedule_version=new_version,
            confirmed_at=datetime.fromisoformat(row["confirmed_at"]),
        )

    def list_audit_events(self, patient_id: str, actor_user_id: str) -> list[AuditEventRecord]:
        self.assert_patient_access(patient_id, actor_user_id)
        rows = self._conn.execute(
            "SELECT * FROM audit_events WHERE patient_id = ? ORDER BY created_at ASC",
            (patient_id,),
        ).fetchall()
        return [
            AuditEventRecord(
                id=r["id"],
                patient_id=r["patient_id"],
                actor_id=r["actor_id"],
                entity_type=r["entity_type"],
                entity_id=r["entity_id"],
                action=r["action"],
                before_data=json.loads(r["before_json"]) if r["before_json"] else None,
                after_data=json.loads(r["after_json"]) if r["after_json"] else None,
                created_at=datetime.fromisoformat(r["created_at"]),
            )
            for r in rows
        ]

    def _insert_audit_event(
        self,
        *,
        patient_id: str,
        actor_id: str,
        entity_type: str,
        entity_id: str,
        action: str,
        before_data: dict[str, Any] | None,
        after_data: dict[str, Any] | None,
        created_at: datetime,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO audit_events (
                id, patient_id, actor_id, entity_type, entity_id,
                action, before_json, after_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid4()),
                patient_id,
                actor_id,
                entity_type,
                entity_id,
                action,
                json.dumps(before_data) if before_data is not None else None,
                json.dumps(after_data) if after_data is not None else None,
                created_at.isoformat(),
            ),
        )

    def bind_demo_approval(
        self,
        namespace: UUID,
        due_local: datetime,
        approved_at: datetime,
        actor: str,
    ) -> DemoBinding:
        """Mirror only the fixed, explicitly approved development fixture; create no contact."""
        binding = DemoBinding(
            patient_id=uuid5(namespace, "patient"),
            schedule_id=uuid5(namespace, "schedule"),
            event_id=uuid5(namespace, "event"),
        )
        patient, schedule = str(binding.patient_id), str(binding.schedule_id)
        consult, rx, med = (
            str(uuid5(namespace, name)) for name in ("consultation", "prescription", "medicine")
        )
        timestamp = approved_at.astimezone(UTC).isoformat()
        day = due_local.date().isoformat()
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if self._conn.execute(
                "SELECT 1 FROM medication_schedules WHERE id=?", (schedule,)
            ).fetchone():
                self.get_schedule_for_actor(schedule, actor)
                return binding
            self._conn.execute(
                """INSERT INTO patients (id, owner_user_id, display_name, preferred_language, timezone, created_at)
                   VALUES (?, ?, 'DEMO', 'en', 'Asia/Kolkata', ?)""",
                (patient, actor, timestamp),
            )
            self._conn.execute(
                """INSERT INTO consultations (id, patient_id, language_hint, transcription_status, created_at, updated_at)
                   VALUES (?, ?, 'en', 'UNAVAILABLE', ?, ?)""",
                (consult, patient, timestamp, timestamp),
            )
            self._conn.execute(
                """INSERT INTO prescriptions (id, patient_id, consultation_id, status, confirmed_by, confirmed_at, created_at, updated_at)
                   VALUES (?, ?, ?, 'CONFIRMED', 'DEMO', ?, ?, ?)""",
                (rx, patient, consult, timestamp, timestamp, timestamp),
            )
            self._conn.execute(
                """INSERT INTO medications (id, patient_id, prescription_id, name, dose_instruction,
                   source_quote, review_status, created_at, updated_at) VALUES (?, ?, ?, 'DEMO Medicine',
                   'Practice reminder only. No medicine is needed.', 'DEMO', 'CONFIRMED', ?, ?)""",
                (med, patient, rx, timestamp, timestamp),
            )
            self._conn.execute(
                """INSERT INTO medication_schedules (id, medication_id, patient_id, prescription_id,
                   frequency, local_times_json, start_date, end_date, timezone, is_active, confirmed_at,
                   created_at, updated_at) VALUES (?, ?, ?, ?, 'once_daily', ?, ?, ?, 'Asia/Kolkata', 1, ?, ?, ?)""",
                (
                    schedule,
                    med,
                    patient,
                    rx,
                    json.dumps([due_local.strftime("%H:%M")]),
                    day,
                    day,
                    timestamp,
                    timestamp,
                    timestamp,
                ),
            )
            self._insert_audit_event(
                patient_id=patient,
                actor_id=actor,
                entity_type="schedule",
                entity_id=schedule,
                action="demo_approval_mirrored",
                before_data=None,
                after_data={"schedule_version": 1},
                created_at=approved_at,
            )
        return binding

    def sync_reminder_events(
        self,
        items: list[ReminderEventSyncItem],
        actor_user_id: str,
    ) -> list[ReminderEventRecord]:
        """Idempotently persist local reminder events with conflict protection."""
        now = self._reminder_clock()
        synced_ids: list[str] = []
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            for item in items:
                self.assert_patient_access(str(item.patient_id), actor_user_id)
                schedule = self.get_schedule_for_actor(str(item.schedule_id), actor_user_id)
                if schedule.patient_id != str(item.patient_id):
                    raise HTTPException(403, "Schedule does not belong to this patient.")
                existing = self._conn.execute(
                    """SELECT * FROM reminder_events WHERE idempotency_key = ? OR id = ?
                       OR (schedule_id = ? AND julianday(scheduled_at_utc) = julianday(?))""",
                    (
                        item.idempotency_key,
                        str(item.event_id),
                        str(item.schedule_id),
                        item.scheduled_at_utc.isoformat(),
                    ),
                ).fetchone()
                if existing is not None and (
                    existing["id"] != str(item.event_id)
                    or existing["idempotency_key"] != item.idempotency_key
                    or existing["patient_id"] != str(item.patient_id)
                    or existing["schedule_id"] != str(item.schedule_id)
                    or datetime.fromisoformat(existing["scheduled_at_utc"]) != item.scheduled_at_utc
                ):
                    raise HTTPException(
                        409, "Reminder identity conflicts with the saved occurrence."
                    )
                if existing is not None and existing["status"] in ("ACKNOWLEDGED", "CANCELLED"):
                    synced_ids.append(existing["id"])
                    continue
                if (
                    existing
                    and existing["status"] == "UNCONFIRMED"
                    and item.status in (ReminderStatus.PENDING, ReminderStatus.SNOOZED)
                ):
                    synced_ids.append(existing["id"])
                    continue
                if item.status == ReminderStatus.SNOOZED and item.snoozed_until is None:
                    raise HTTPException(422, "A snoozed reminder needs a new time.")
                if item.snoozed_until is not None and item.snoozed_until <= item.scheduled_at_utc:
                    raise HTTPException(422, "The snooze time must follow the original due time.")
                prior_snooze = _parse_dt_or_none(existing["snoozed_until"]) if existing else None
                if (
                    existing
                    and prior_snooze
                    and (
                        item.status == ReminderStatus.PENDING
                        or (
                            item.status == ReminderStatus.SNOOZED
                            and (item.snoozed_until is None or item.snoozed_until <= prior_snooze)
                        )
                    )
                ):
                    synced_ids.append(existing["id"])
                    continue
                if item.status == ReminderStatus.UNCONFIRMED:
                    local = item.scheduled_at_utc.astimezone(ZoneInfo(schedule.timezone))
                    in_range = self._conn.execute(
                        """SELECT 1 FROM medication_schedules WHERE id=? AND
                           (start_date IS NULL OR start_date<=?) AND (end_date IS NULL OR end_date>=?)""",
                        (schedule.id, local.date().isoformat(), local.date().isoformat()),
                    ).fetchone()
                    if (
                        not schedule.is_active
                        or not in_range
                        or item.acknowledged_at is not None
                        or local.strftime("%H:%M") not in schedule.local_times
                    ):
                        raise HTTPException(409, "Reminder does not match an active approved time.")
                    anchor = max(
                        (v for v in (prior_snooze, item.snoozed_until) if v is not None),
                        default=None,
                    )
                    # Mirror the phone's default 15-minute grace and two 15-minute retries.
                    deadline = (anchor + timedelta(minutes=15) if anchor else
                                item.scheduled_at_utc + timedelta(minutes=45))
                    if item.unconfirmed_at is None or min(now, item.unconfirmed_at) < deadline:
                        if existing and prior_snooze and existing["status"] == "SNOOZED":
                            synced_ids.append(existing["id"])
                            continue
                        raise HTTPException(409, "The reminder grace period has not elapsed.")
                if existing is None:
                    self._conn.execute(
                        """
                        INSERT INTO reminder_events (
                            id, patient_id, schedule_id, scheduled_at_utc, scheduled_local_time,
                            status, acknowledged_at, snoozed_until, unconfirmed_at,
                            escalation_status, idempotency_key, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(item.event_id),
                            str(item.patient_id),
                            str(item.schedule_id),
                            item.scheduled_at_utc.isoformat(),
                            item.scheduled_at_utc.astimezone(ZoneInfo(schedule.timezone)).isoformat(),
                            item.status.value,
                            _iso_or_none(item.acknowledged_at),
                            _iso_or_none(item.snoozed_until),
                            _iso_or_none(item.unconfirmed_at),
                            EscalationStatus.ELIGIBLE.value
                            if item.status == ReminderStatus.UNCONFIRMED
                            else EscalationStatus.NONE.value,
                            item.idempotency_key,
                            now.isoformat(),
                            now.isoformat(),
                        ),
                    )
                    synced_ids.append(str(item.event_id))
                else:
                    next_escalation = existing["escalation_status"]
                    if item.status == ReminderStatus.ACKNOWLEDGED:
                        next_escalation = EscalationStatus.NONE.value
                    elif (
                        item.status == ReminderStatus.UNCONFIRMED
                        and existing["escalation_status"] == EscalationStatus.NONE.value
                    ):
                        next_escalation = EscalationStatus.ELIGIBLE.value

                    self._conn.execute(
                        """
                        UPDATE reminder_events
                        SET status = ?, acknowledged_at = COALESCE(?, acknowledged_at),
                            snoozed_until = COALESCE(?, snoozed_until),
                            unconfirmed_at = COALESCE(?, unconfirmed_at),
                            escalation_status = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            item.status.value,
                            _iso_or_none(item.acknowledged_at),
                            _iso_or_none(item.snoozed_until),
                            _iso_or_none(item.unconfirmed_at),
                            next_escalation,
                            now.isoformat(),
                            existing["id"],
                        ),
                    )
                    synced_ids.append(str(existing["id"]))

        return [self.get_reminder_event_by_id(eid) for eid in synced_ids]

    def get_reminder_event_by_id(self, event_id: str) -> ReminderEventRecord:
        row = self._conn.execute(
            "SELECT * FROM reminder_events WHERE id = ?",
            (event_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reminder event not found.")
        return self._row_to_reminder_event(row)

    def list_reminder_events_for_patient(
        self,
        patient_id: str,
        actor_user_id: str,
    ) -> list[ReminderEventRecord]:
        self.assert_patient_access(patient_id, actor_user_id)
        rows = self._conn.execute(
            "SELECT * FROM reminder_events WHERE patient_id = ? ORDER BY scheduled_at_utc ASC",
            (patient_id,),
        ).fetchall()
        return [self._row_to_reminder_event(r) for r in rows]

    def upsert_caregiver(
        self,
        body: CaregiverCreate,
        actor_user_id: str,
    ) -> CaregiverRecord:
        patient_id = str(body.patient_id)
        self.assert_patient_access(patient_id, actor_user_id)
        now = datetime.now(UTC)
        cg_id = str(uuid4())
        with self._conn:
            if body.is_primary:
                self._conn.execute(
                    "UPDATE caregivers SET is_primary = 0 WHERE patient_id = ?",
                    (patient_id,),
                )
            self._conn.execute(
                """
                INSERT INTO caregivers (
                    id, patient_id, caregiver_user_id, display_name, phone_e164,
                    is_primary, whatsapp_opt_in_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cg_id,
                    patient_id,
                    actor_user_id,
                    body.display_name,
                    body.phone_e164,
                    1 if body.is_primary else 0,
                    _iso_or_none(body.whatsapp_opt_in_at),
                    now.isoformat(),
                ),
            )
            self._insert_audit_event(
                patient_id=patient_id,
                actor_id=actor_user_id,
                entity_type="caregiver",
                entity_id=cg_id,
                action="caregiver_updated",
                before_data=None,
                after_data={"caregiver_id": cg_id, "is_primary": body.is_primary},
                created_at=now,
            )
        row = self._conn.execute("SELECT * FROM caregivers WHERE id=?", (cg_id,)).fetchone()
        return self._row_to_caregiver(row)

    def get_primary_caregiver(
        self,
        patient_id: str,
        actor_user_id: str,
    ) -> CaregiverRecord | None:
        self.assert_patient_access(patient_id, actor_user_id)
        return self.get_primary_caregiver_internal(patient_id)

    def get_primary_caregiver_internal(self, patient_id: str) -> CaregiverRecord | None:
        row = self._conn.execute(
            """
            SELECT * FROM caregivers
            WHERE patient_id = ? AND is_primary = 1
            ORDER BY created_at DESC LIMIT 1
            """,
            (patient_id,),
        ).fetchone()
        if row is None:
            return None
        return self._row_to_caregiver(row)

    @staticmethod
    def _row_to_caregiver(row: sqlite3.Row) -> CaregiverRecord:
        return CaregiverRecord(
            id=row["id"],
            patient_id=row["patient_id"],
            display_name=row["display_name"],
            phone_e164=row["phone_e164"],
            is_primary=bool(row["is_primary"]),
            whatsapp_opt_in_at=_parse_dt_or_none(row["whatsapp_opt_in_at"]),
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    def get_schedule_display_label(self, schedule_id: str) -> str:
        row = self._conn.execute(
            """
            SELECT m.name, m.strength, m.formulation
            FROM medication_schedules ms
            JOIN medications m ON m.id = ms.medication_id
            WHERE ms.id = ?
            """,
            (schedule_id,),
        ).fetchone()
        if row is None:
            return "Scheduled medicine"
        return " ".join(p for p in (row["name"], row["strength"], row["formulation"]) if p)

    def get_notification_attempt_by_key(
        self,
        idempotency_key: str,
    ) -> NotificationAttemptRecord | None:
        row = self._conn.execute(
            "SELECT * FROM notification_attempts WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if row is None:
            return None
        return self._row_to_notification_attempt(row)

    def claim_whatsapp_attempt(
        self,
        event_id: str,
        key: str,
        *,
        mocked: bool,
    ) -> tuple[NotificationAttemptRecord, CaregiverRecord | None] | None:
        """Commit the unique reservation and consent decision before contacting Meta."""
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            event = self.get_reminder_event_by_id(event_id)
            if (
                event.status != ReminderStatus.UNCONFIRMED
                or event.escalation_status != EscalationStatus.ELIGIBLE
            ):
                return None
            caregiver = self.get_primary_caregiver_internal(event.patient_id)
            reason = None
            active = self._conn.execute(
                "SELECT 1 FROM medication_schedules WHERE id=? AND patient_id=? AND is_active=1",
                (event.schedule_id, event.patient_id),
            ).fetchone()
            if active is None:
                reason = "schedule_inactive"
            elif caregiver is None:
                reason = "no_primary_caregiver"
            elif caregiver.whatsapp_opt_in_at is None:
                reason = "whatsapp_opt_in_missing"
            row = self._conn.execute(
                """INSERT INTO notification_attempts
                   (id, reminder_event_id, channel, request_status, attempted_at, error_code, idempotency_key, mocked)
                   VALUES (?, ?, 'whatsapp', ?, ?, ?, ?, ?)
                   ON CONFLICT(idempotency_key) DO NOTHING""",
                (
                    str(uuid4()),
                    event_id,
                    "FAILED" if reason else "PENDING",
                    datetime.now(UTC).isoformat(),
                    reason,
                    key,
                    int(mocked),
                ),
            )
            if row.rowcount != 1:
                return None
            if reason:
                self._conn.execute(
                    "UPDATE reminder_events SET escalation_status='FAILED' WHERE id=?", (event_id,)
                )
            attempt = self.get_notification_attempt_by_key(key)
            assert attempt is not None
            return attempt, caregiver if reason is None else None

    def finish_whatsapp_attempt(
        self,
        attempt: NotificationAttemptRecord,
        request_status: str,
        message_id: str | None,
        error_code: str | None,
    ) -> NotificationAttemptRecord:
        with self._conn:
            updated = self._conn.execute(
                """UPDATE notification_attempts SET request_status=?, provider_message_id=?, error_code=?
                   WHERE id=? AND request_status='PENDING' AND delivery_status IS NULL""",
                (request_status, message_id, error_code, attempt.id),
            )
            if updated.rowcount:
                escalation = {"ACCEPTED": "SUBMITTED", "FAILED": "FAILED"}.get(
                    request_status, "ELIGIBLE"
                )
                self._conn.execute(
                    """UPDATE reminder_events SET escalation_status=?, updated_at=?
                       WHERE id=? AND status='UNCONFIRMED'""",
                    (escalation, datetime.now(UTC).isoformat(), attempt.reminder_event_id),
                )
        found = self.get_notification_attempt_by_key(attempt.idempotency_key)
        assert found is not None
        return found

    def update_notification_delivery_status(
        self,
        provider_message_id: str,
        delivery_status: str,
        callback_key: str | None = None,
    ) -> NotificationAttemptRecord | None:
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                """SELECT * FROM notification_attempts WHERE provider_message_id=?
                   OR (idempotency_key=? AND provider_message_id IS NULL AND request_status='PENDING')""",
                (provider_message_id, callback_key),
            ).fetchone()
            if row is None:
                return None
            # A delayed sent/failed callback cannot undo observed delivery or read.
            rank = {None: 0, "sent": 1, "failed": 2, "delivered": 3, "read": 4}
            if rank[delivery_status] > rank[row["delivery_status"]]:
                self._conn.execute(
                    """UPDATE notification_attempts SET request_status='ACCEPTED',
                       provider_message_id=?, delivery_status=?, error_code=NULL WHERE id=?""",
                    (provider_message_id, delivery_status, row["id"]),
                )
                escalation = {
                    "read": "DELIVERED",
                    "delivered": "DELIVERED",
                    "sent": "SENT",
                    "failed": "FAILED",
                }
                self._conn.execute(
                    """UPDATE reminder_events SET escalation_status=?, updated_at=?
                       WHERE id=? AND status='UNCONFIRMED'""",
                    (
                        escalation[delivery_status],
                        datetime.now(UTC).isoformat(),
                        row["reminder_event_id"],
                    ),
                )
            return self.get_notification_attempt_by_key(row["idempotency_key"])

    def list_notification_attempts_for_patient(
        self,
        patient_id: str,
        actor_user_id: str,
    ) -> list[NotificationAttemptRecord]:
        self.assert_patient_access(patient_id, actor_user_id)
        rows = self._conn.execute(
            """
            SELECT na.*
            FROM notification_attempts na
            JOIN reminder_events re ON re.id = na.reminder_event_id
            WHERE re.patient_id = ?
            ORDER BY na.attempted_at ASC
            """,
            (patient_id,),
        ).fetchall()
        return [self._row_to_notification_attempt(r) for r in rows]

    def list_expired_audio_consultations(self, cutoff_utc: datetime) -> list[tuple[str, str]]:
        rows = self._conn.execute(
            """
            SELECT id, storage_key FROM consultations
            WHERE storage_key IS NOT NULL
              AND retention_delete_at IS NOT NULL
              AND retention_delete_at <= ?
            """,
            (cutoff_utc.isoformat(),),
        ).fetchall()
        return [(str(r["id"]), str(r["storage_key"])) for r in rows]

    def has_audio_reference(self, storage_key: str) -> bool:
        return self._conn.execute(
            "SELECT 1 FROM consultations WHERE storage_key = ? LIMIT 1", (storage_key,)
        ).fetchone() is not None

    def clear_consultation_audio_key(self, consultation_id: str, storage_key: str) -> bool:
        with self._conn:
            return self._conn.execute(
                "UPDATE consultations SET storage_key = NULL WHERE id = ? AND storage_key = ?",
                (consultation_id, storage_key),
            ).rowcount == 1

    @staticmethod
    def _row_to_notification_attempt(row: sqlite3.Row) -> NotificationAttemptRecord:
        return NotificationAttemptRecord(
            mocked=bool(row["mocked"]),
            id=row["id"],
            reminder_event_id=row["reminder_event_id"],
            channel=row["channel"],
            provider_message_id=row["provider_message_id"],
            request_status=row["request_status"],
            delivery_status=row["delivery_status"],
            attempted_at=datetime.fromisoformat(row["attempted_at"]),
            error_code=row["error_code"],
            idempotency_key=row["idempotency_key"],
        )

    @staticmethod
    def _row_to_reminder_event(row: sqlite3.Row) -> ReminderEventRecord:
        return ReminderEventRecord(
            id=row["id"],
            patient_id=row["patient_id"],
            schedule_id=row["schedule_id"],
            scheduled_at_utc=datetime.fromisoformat(row["scheduled_at_utc"]),
            scheduled_local_time=row["scheduled_local_time"],
            status=ReminderStatus(row["status"]),
            acknowledged_at=_parse_dt_or_none(row["acknowledged_at"]),
            snoozed_until=_parse_dt_or_none(row["snoozed_until"]),
            unconfirmed_at=_parse_dt_or_none(row["unconfirmed_at"]),
            escalation_status=EscalationStatus(row["escalation_status"]),
            idempotency_key=row["idempotency_key"],
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    @staticmethod
    def _row_to_patient(row: sqlite3.Row) -> PatientRecord:
        return PatientRecord(
            id=row["id"],
            owner_user_id=row["owner_user_id"],
            display_name=row["display_name"],
            preferred_language=LanguageCode(row["preferred_language"]),
            timezone=row["timezone"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    @staticmethod
    def _row_to_consultation(row: sqlite3.Row) -> ConsultationRecord:
        return ConsultationRecord(
            id=row["id"],
            patient_id=row["patient_id"],
            language_hint=row["language_hint"],
            storage_key=row["storage_key"],
            audio_encoding=row["audio_encoding"],
            audio_sample_rate_hz=row["audio_sample_rate_hz"],
            audio_duration_seconds=row["audio_duration_seconds"],
            transcript_text=row["transcript_text"],
            original_transcript_text=row["original_transcript_text"],
            detected_language=row["detected_language"],
            transcription_status=TranscriptionStatus(row["transcription_status"]),
            edited_by_user=bool(row["edited_by_user"]),
            error_code=row["error_code"],
            error_message=row["error_message"],
            recorded_at=_parse_dt_or_none(row["recorded_at"]),
            retention_delete_at=_parse_dt_or_none(row["retention_delete_at"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )
