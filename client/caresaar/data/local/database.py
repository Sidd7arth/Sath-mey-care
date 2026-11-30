"""Durable SQLite local persistence for offline reminder execution and sync outbox."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from caresaar.core.time.clock import utc_now
from caresaar.domain.model.models import (
    CaregiverContact,
    ConfirmedMedication,
    MedicationSchedule,
    OutboxOperation,
    OutboxStatus,
    PatientProfile,
    ReminderEvent,
    ReminderStatus,
)
from caresaar.scheduling.state.state_machine import (
    EscalationPolicy,
    is_eligible_for_unconfirmed_escalation,
    validate_transition,
)

_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS patient_profiles (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    preferred_language TEXT NOT NULL CHECK (preferred_language IN ('en', 'hi')),
    timezone TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS caregivers (
    id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL REFERENCES patient_profiles(id) ON DELETE CASCADE,
    display_name TEXT NOT NULL,
    phone_e164 TEXT NOT NULL,
    is_primary INTEGER NOT NULL DEFAULT 1,
    whatsapp_opt_in_at_utc TEXT,
    updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS confirmed_medications (
    id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL REFERENCES patient_profiles(id) ON DELETE CASCADE,
    prescription_id TEXT NOT NULL,
    name TEXT NOT NULL,
    brand_name TEXT,
    generic_name TEXT,
    strength TEXT,
    formulation TEXT,
    dose_instruction TEXT,
    image_path TEXT,
    image_url TEXT,
    image_source TEXT,
    image_match_status TEXT NOT NULL DEFAULT 'UNAVAILABLE',
    source_quote TEXT NOT NULL DEFAULT '',
    confirmed_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS medication_schedules (
    id TEXT PRIMARY KEY,
    medication_id TEXT NOT NULL REFERENCES confirmed_medications(id) ON DELETE CASCADE,
    patient_id TEXT NOT NULL REFERENCES patient_profiles(id) ON DELETE CASCADE,
    frequency TEXT NOT NULL,
    local_times_json TEXT NOT NULL,
    food_instruction TEXT,
    start_date TEXT,
    end_date TEXT,
    timezone TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    schedule_version INTEGER NOT NULL DEFAULT 1,
    confirmed_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reminder_events (
    id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL REFERENCES patient_profiles(id) ON DELETE CASCADE,
    schedule_id TEXT NOT NULL REFERENCES medication_schedules(id) ON DELETE CASCADE,
    scheduled_at_utc TEXT NOT NULL,
    scheduled_local_time TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'ACKNOWLEDGED', 'SNOOZED', 'UNCONFIRMED', 'CANCELLED')),
    acknowledged_at_utc TEXT,
    snoozed_until_utc TEXT,
    unconfirmed_at_utc TEXT,
    idempotency_key TEXT NOT NULL UNIQUE,
    updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cached_media (
    cache_key TEXT PRIMARY KEY,
    media_type TEXT NOT NULL,
    phrase_hash TEXT,
    local_path TEXT NOT NULL,
    schedule_version INTEGER NOT NULL DEFAULT 1,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_outbox (
    id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL UNIQUE,
    operation_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    payload_version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'IN_FLIGHT', 'COMPLETED', 'FAILED')),
    retry_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reminder_presentations (
    event_id TEXT NOT NULL REFERENCES reminder_events(id) ON DELETE CASCADE,
    due_at_utc TEXT NOT NULL,
    PRIMARY KEY (event_id, due_at_utc)
);

CREATE TABLE IF NOT EXISTS sync_metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
"""


def _dt_to_iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


def _iso_to_dt(raw: str | None) -> datetime | None:
    return datetime.fromisoformat(raw) if raw else None


class LocalDatabase:
    """SQLite-backed offline data store for Caresaar."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def upsert_patient(self, profile: PatientProfile) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO patient_profiles (id, display_name, preferred_language, timezone, updated_at_utc)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    display_name = excluded.display_name,
                    preferred_language = excluded.preferred_language,
                    timezone = excluded.timezone,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    profile.id,
                    profile.display_name,
                    profile.preferred_language,
                    profile.timezone,
                    profile.updated_at_utc.isoformat(),
                ),
            )

    def get_primary_patient(self) -> PatientProfile | None:
        row = self._conn.execute(
            "SELECT * FROM patient_profiles ORDER BY updated_at_utc DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        return PatientProfile(
            id=row["id"],
            display_name=row["display_name"],
            preferred_language=row["preferred_language"],
            timezone=row["timezone"],
            updated_at_utc=datetime.fromisoformat(row["updated_at_utc"]),
        )

    def upsert_caregiver(self, caregiver: CaregiverContact) -> None:
        with self._conn:
            if caregiver.is_primary:
                self._conn.execute(
                    "UPDATE caregivers SET is_primary = 0 WHERE patient_id = ? AND id != ?",
                    (caregiver.patient_id, caregiver.id),
                )
            self._conn.execute(
                """
                INSERT INTO caregivers (
                    id, patient_id, display_name, phone_e164, is_primary,
                    whatsapp_opt_in_at_utc, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    display_name = excluded.display_name,
                    phone_e164 = excluded.phone_e164,
                    is_primary = excluded.is_primary,
                    whatsapp_opt_in_at_utc = excluded.whatsapp_opt_in_at_utc,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    caregiver.id,
                    caregiver.patient_id,
                    caregiver.display_name,
                    caregiver.phone_e164,
                    1 if caregiver.is_primary else 0,
                    _dt_to_iso(caregiver.whatsapp_opt_in_at_utc),
                    caregiver.updated_at_utc.isoformat(),
                ),
            )

    def get_primary_caregiver(self, patient_id: str) -> CaregiverContact | None:
        row = self._conn.execute(
            """
            SELECT * FROM caregivers
            WHERE patient_id = ? AND is_primary = 1
            ORDER BY updated_at_utc DESC LIMIT 1
            """,
            (patient_id,),
        ).fetchone()
        if row is None:
            return None
        return CaregiverContact(
            id=row["id"],
            patient_id=row["patient_id"],
            display_name=row["display_name"],
            phone_e164=row["phone_e164"],
            is_primary=bool(row["is_primary"]),
            whatsapp_opt_in_at_utc=_iso_to_dt(row["whatsapp_opt_in_at_utc"]),
            updated_at_utc=datetime.fromisoformat(row["updated_at_utc"]),
        )

    def save_confirmed_medication_and_schedule(
        self,
        medication: ConfirmedMedication,
        schedule: MedicationSchedule,
    ) -> None:
        self.save_confirmed_schedules([(medication, schedule)])

    def save_confirmed_schedules(
        self, records: Iterable[tuple[ConfirmedMedication, MedicationSchedule]]
    ) -> None:
        """Commit all approved medication/schedule pairs together."""
        with self._conn:
            for medication, schedule in records:
                self._write_confirmed_schedule(medication, schedule)

    def _write_confirmed_schedule(
        self, medication: ConfirmedMedication, schedule: MedicationSchedule
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO confirmed_medications (
                id, patient_id, prescription_id, name, brand_name, generic_name,
                strength, formulation, dose_instruction, image_path, image_url,
                image_source, image_match_status, source_quote, confirmed_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name, brand_name = excluded.brand_name,
                generic_name = excluded.generic_name, strength = excluded.strength,
                formulation = excluded.formulation, dose_instruction = excluded.dose_instruction,
                image_path = excluded.image_path, image_url = excluded.image_url,
                image_source = excluded.image_source, image_match_status = excluded.image_match_status,
                source_quote = excluded.source_quote, confirmed_at_utc = excluded.confirmed_at_utc
            """,
            (
                medication.id,
                medication.patient_id,
                medication.prescription_id,
                medication.name,
                medication.brand_name,
                medication.generic_name,
                medication.strength,
                medication.formulation,
                medication.dose_instruction,
                medication.image_path,
                medication.image_url,
                medication.image_source,
                medication.image_match_status,
                medication.source_quote,
                medication.confirmed_at_utc.isoformat(),
            ),
        )
        self._conn.execute(
            """
            INSERT INTO medication_schedules (
                id, medication_id, patient_id, frequency, local_times_json,
                food_instruction, start_date, end_date, timezone, is_active,
                schedule_version, confirmed_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                frequency = excluded.frequency, local_times_json = excluded.local_times_json,
                food_instruction = excluded.food_instruction, start_date = excluded.start_date,
                end_date = excluded.end_date, timezone = excluded.timezone,
                is_active = excluded.is_active, schedule_version = excluded.schedule_version,
                confirmed_at_utc = excluded.confirmed_at_utc
            """,
            (
                schedule.id,
                schedule.medication_id,
                schedule.patient_id,
                schedule.frequency,
                json.dumps(list(schedule.local_times)),
                schedule.food_instruction,
                schedule.start_date.isoformat() if schedule.start_date else None,
                schedule.end_date.isoformat() if schedule.end_date else None,
                schedule.timezone,
                1 if schedule.is_active else 0,
                schedule.schedule_version,
                schedule.confirmed_at_utc.isoformat(),
            ),
        )

    def upsert_reminder_event(self, event: ReminderEvent) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO reminder_events (
                    id, patient_id, schedule_id, scheduled_at_utc, scheduled_local_time,
                    status, acknowledged_at_utc, snoozed_until_utc, unconfirmed_at_utc,
                    idempotency_key, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(idempotency_key) DO NOTHING
                """,
                (
                    event.id,
                    event.patient_id,
                    event.schedule_id,
                    event.scheduled_at_utc.isoformat(),
                    event.scheduled_local_time,
                    event.status.value,
                    _dt_to_iso(event.acknowledged_at_utc),
                    _dt_to_iso(event.snoozed_until_utc),
                    _dt_to_iso(event.unconfirmed_at_utc),
                    event.idempotency_key or event.id,
                    event.updated_at_utc.isoformat(),
                ),
            )

    def acknowledge_reminder_atomic(
        self,
        event_id: str,
        acknowledged_at: datetime | None = None,
    ) -> ReminderEvent:
        """Persist acknowledgement locally and append an outbox operation in one transaction."""
        ack_time = (acknowledged_at or utc_now()).astimezone(UTC)
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                "SELECT * FROM reminder_events WHERE id = ?",
                (event_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Reminder event not found: {event_id}")

            current_status = ReminderStatus(row["status"])
            if current_status == ReminderStatus.ACKNOWLEDGED:
                return self._row_to_reminder(row)
            validate_transition(current_status, ReminderStatus.ACKNOWLEDGED)

            self._conn.execute(
                """
                UPDATE reminder_events
                SET status = ?, acknowledged_at_utc = ?, updated_at_utc = ?
                WHERE id = ?
                """,
                (
                    ReminderStatus.ACKNOWLEDGED.value,
                    ack_time.isoformat(),
                    ack_time.isoformat(),
                    event_id,
                ),
            )
            self._enqueue_outbox(
                operation_id=f"ack:{event_id}",
                operation_type="reminder_event_sync",
                payload=self._event_sync_payload(
                    row=row,
                    status=ReminderStatus.ACKNOWLEDGED,
                    acknowledged_at=ack_time,
                    snoozed_until=_iso_to_dt(row["snoozed_until_utc"]),
                    unconfirmed_at=_iso_to_dt(row["unconfirmed_at_utc"]),
                ),
                now=ack_time,
            )
            updated = self._conn.execute(
                "SELECT * FROM reminder_events WHERE id = ?",
                (event_id,),
            ).fetchone()
            return self._row_to_reminder(updated)

    def snooze_reminder_atomic(
        self,
        event_id: str,
        snooze_until_utc: datetime,
        now_utc: datetime | None = None,
    ) -> ReminderEvent:
        """Record snooze state locally and enqueue outbox sync in one transaction."""
        ts = (now_utc or utc_now()).astimezone(UTC)
        snooze_until_utc = snooze_until_utc.astimezone(UTC)
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                "SELECT * FROM reminder_events WHERE id = ?",
                (event_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Reminder event not found: {event_id}")
            current_status = ReminderStatus(row["status"])
            prior_snooze = _iso_to_dt(row["snoozed_until_utc"])
            if current_status == ReminderStatus.SNOOZED and prior_snooze and ts < prior_snooze:
                return self._row_to_reminder(row)
            if snooze_until_utc <= ts:
                raise ValueError("Snooze time must be in the future.")
            validate_transition(current_status, ReminderStatus.SNOOZED)

            self._conn.execute(
                """
                UPDATE reminder_events
                SET status = ?, snoozed_until_utc = ?, updated_at_utc = ?
                WHERE id = ?
                """,
                (
                    ReminderStatus.SNOOZED.value,
                    snooze_until_utc.isoformat(),
                    ts.isoformat(),
                    event_id,
                ),
            )
            self._enqueue_outbox(
                operation_id=f"snooze:{event_id}:{snooze_until_utc.isoformat()}",
                operation_type="reminder_event_sync",
                payload=self._event_sync_payload(
                    row=row,
                    status=ReminderStatus.SNOOZED,
                    acknowledged_at=None,
                    snoozed_until=snooze_until_utc,
                    unconfirmed_at=None,
                ),
                now=ts,
            )
            updated = self._conn.execute(
                "SELECT * FROM reminder_events WHERE id = ?",
                (event_id,),
            ).fetchone()
            return self._row_to_reminder(updated)

    def mark_unconfirmed_atomic(
        self,
        event_id: str,
        unconfirmed_at: datetime | None = None,
        policy: EscalationPolicy | None = None,
    ) -> ReminderEvent:
        """Transition overdue unacknowledged event to UNCONFIRMED and queue caregiver escalation."""
        ts = unconfirmed_at or utc_now()
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                "SELECT * FROM reminder_events WHERE id = ?",
                (event_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Reminder event not found: {event_id}")
            current_status = ReminderStatus(row["status"])
            current = self._row_to_reminder(row)
            if not is_eligible_for_unconfirmed_escalation(current, ts, policy or EscalationPolicy()):
                return current
            validate_transition(current_status, ReminderStatus.UNCONFIRMED)

            self._conn.execute(
                """
                UPDATE reminder_events
                SET status = ?, unconfirmed_at_utc = ?, updated_at_utc = ?
                WHERE id = ?
                """,
                (
                    ReminderStatus.UNCONFIRMED.value,
                    ts.isoformat(),
                    ts.isoformat(),
                    event_id,
                ),
            )
            self._enqueue_outbox(
                operation_id=f"unconfirmed:{event_id}",
                operation_type="reminder_event_sync",
                payload=self._event_sync_payload(
                    row=row,
                    status=ReminderStatus.UNCONFIRMED,
                    acknowledged_at=None,
                    snoozed_until=_iso_to_dt(row["snoozed_until_utc"]),
                    unconfirmed_at=ts,
                ),
                now=ts,
            )
            updated = self._conn.execute(
                "SELECT * FROM reminder_events WHERE id = ?",
                (event_id,),
            ).fetchone()
            return self._row_to_reminder(updated)

    def cancel_future_events_for_schedule(
        self,
        schedule_id: str,
        after_utc: datetime,
    ) -> list[str]:
        """Cancel pending/snoozed future events when a confirmed schedule is edited or disabled."""
        with self._conn:
            rows = self._conn.execute(
                """
                SELECT id FROM reminder_events
                WHERE schedule_id = ?
                  AND scheduled_at_utc >= ?
                  AND status IN ('PENDING', 'SNOOZED')
                """,
                (schedule_id, after_utc.isoformat()),
            ).fetchall()
            ids = [str(r["id"]) for r in rows]
            if ids:
                now_iso = utc_now().isoformat()
                self._conn.executemany(
                    "UPDATE reminder_events SET status = ?, updated_at_utc = ? WHERE id = ?",
                    [(ReminderStatus.CANCELLED.value, now_iso, eid) for eid in ids],
                )
            return ids

    def list_active_schedules(self, patient_id: str) -> list[MedicationSchedule]:
        rows = self._conn.execute(
            "SELECT * FROM medication_schedules WHERE patient_id = ? AND is_active = 1",
            (patient_id,),
        ).fetchall()
        return [
            MedicationSchedule(
                id=r["id"],
                medication_id=r["medication_id"],
                patient_id=r["patient_id"],
                frequency=r["frequency"],
                local_times=tuple(json.loads(r["local_times_json"])),
                food_instruction=r["food_instruction"],
                start_date=date.fromisoformat(r["start_date"]) if r["start_date"] else None,
                end_date=date.fromisoformat(r["end_date"]) if r["end_date"] else None,
                timezone=r["timezone"],
                is_active=bool(r["is_active"]),
                schedule_version=int(r["schedule_version"]),
                confirmed_at_utc=datetime.fromisoformat(r["confirmed_at_utc"]),
            )
            for r in rows
        ]

    def list_upcoming_events(
        self,
        patient_id: str,
        *,
        statuses: tuple[ReminderStatus, ...] = (ReminderStatus.PENDING, ReminderStatus.SNOOZED),
    ) -> list[ReminderEvent]:
        placeholders = ",".join("?" for _ in statuses)
        rows = self._conn.execute(
            f"""
            SELECT * FROM reminder_events
            WHERE patient_id = ? AND status IN ({placeholders})
            ORDER BY scheduled_at_utc ASC
            """,
            (patient_id, *[s.value for s in statuses]),
        ).fetchall()
        return [self._row_to_reminder(r) for r in rows]

    def claim_announcement(self, event: ReminderEvent) -> bool:
        due = (event.snoozed_until_utc or event.scheduled_at_utc).isoformat()
        with self._conn:
            result = self._conn.execute(
                """INSERT OR IGNORE INTO reminder_presentations (event_id, due_at_utc)
                   SELECT id, COALESCE(snoozed_until_utc, scheduled_at_utc)
                   FROM reminder_events WHERE id = ? AND status IN ('PENDING', 'SNOOZED')
                   AND COALESCE(snoozed_until_utc, scheduled_at_utc) = ?""",
                (event.id, due),
            )
            return result.rowcount == 1

    def get_reminder_event(self, event_id: str) -> ReminderEvent | None:
        row = self._conn.execute("SELECT * FROM reminder_events WHERE id = ?", (event_id,)).fetchone()
        return self._row_to_reminder(row) if row is not None else None

    def get_reminder_payload(self, event_id: str) -> dict[str, Any] | None:
        """Load offline reminder display & audio metadata from local SQLite without network calls."""
        row = self._conn.execute(
            """
            SELECT re.*, m.name AS med_name, m.strength, m.formulation,
                   m.dose_instruction, m.image_path, m.image_match_status,
                   ms.food_instruction, ms.schedule_version, ms.is_active
            FROM reminder_events re
            JOIN medication_schedules ms ON ms.id = re.schedule_id
            JOIN confirmed_medications m ON m.id = ms.medication_id
            WHERE re.id = ?
            """,
            (event_id,),
        ).fetchone()
        if row is None:
            return None
        return dict(row)

    def save_cached_media(
        self,
        *,
        cache_key: str,
        media_type: str,
        phrase_hash: str | None,
        local_path: str,
        schedule_version: int,
    ) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO cached_media (
                    cache_key, media_type, phrase_hash, local_path, schedule_version, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    cache_key,
                    media_type,
                    phrase_hash,
                    local_path,
                    schedule_version,
                    utc_now().isoformat(),
                ),
            )

    def get_cached_media_path(self, cache_key: str) -> str | None:
        row = self._conn.execute(
            "SELECT local_path FROM cached_media WHERE cache_key = ?",
            (cache_key,),
        ).fetchone()
        return str(row["local_path"]) if row is not None else None

    def mark_outbox_completed(self, operation_id: str) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE sync_outbox SET status = ?, updated_at_utc = ? WHERE operation_id = ?",
                (OutboxStatus.COMPLETED.value, utc_now().isoformat(), operation_id),
            )

    def mark_outbox_retry(self, operation_id: str, error_message: str, max_retries: int = 5) -> None:
        with self._conn:
            row = self._conn.execute(
                "SELECT retry_count FROM sync_outbox WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if row is None:
                return
            next_count = int(row["retry_count"]) + 1
            next_status = (
                OutboxStatus.FAILED.value
                if next_count >= max_retries
                else OutboxStatus.PENDING.value
            )
            self._conn.execute(
                """
                UPDATE sync_outbox
                SET retry_count = ?, status = ?, last_error = ?, updated_at_utc = ?
                WHERE operation_id = ?
                """,
                (next_count, next_status, error_message[:300], utc_now().isoformat(), operation_id),
            )

    def _enqueue_outbox(
        self,
        *,
        operation_id: str,
        operation_type: str,
        payload: dict[str, Any],
        now: datetime,
    ) -> None:
        self._conn.execute(
            """
            INSERT OR IGNORE INTO sync_outbox (
                id, operation_id, operation_type, payload_json, payload_version,
                status, retry_count, last_error, created_at_utc, updated_at_utc
            ) VALUES (?, ?, ?, ?, 1, ?, 0, NULL, ?, ?)
            """,
            (
                str(uuid4()),
                operation_id,
                operation_type,
                json.dumps(payload),
                OutboxStatus.PENDING.value,
                now.isoformat(),
                now.isoformat(),
            ),
        )

    @staticmethod
    def _event_sync_payload(
        *,
        row: sqlite3.Row,
        status: ReminderStatus,
        acknowledged_at: datetime | None,
        snoozed_until: datetime | None,
        unconfirmed_at: datetime | None,
    ) -> dict[str, Any]:
        return {
            "event_id": row["id"],
            "patient_id": row["patient_id"],
            "schedule_id": row["schedule_id"],
            "scheduled_at_utc": row["scheduled_at_utc"],
            "scheduled_local_time": row["scheduled_local_time"],
            "status": status.value,
            "acknowledged_at": _dt_to_iso(acknowledged_at),
            "snoozed_until": _dt_to_iso(snoozed_until),
            "unconfirmed_at": _dt_to_iso(unconfirmed_at),
            "idempotency_key": row["idempotency_key"],
        }

    def list_pending_outbox(self) -> list[OutboxOperation]:
        rows = self._conn.execute(
            "SELECT * FROM sync_outbox WHERE status = ? ORDER BY rowid ASC",
            (OutboxStatus.PENDING.value,),
        ).fetchall()
        return [
            OutboxOperation(
                id=r["id"],
                operation_id=r["operation_id"],
                operation_type=r["operation_type"],
                payload_json=r["payload_json"],
                payload_version=int(r["payload_version"]),
                status=OutboxStatus(r["status"]),
                retry_count=int(r["retry_count"]),
                last_error=r["last_error"],
                created_at_utc=datetime.fromisoformat(r["created_at_utc"]),
                updated_at_utc=datetime.fromisoformat(r["updated_at_utc"]),
            )
            for r in rows
        ]

    @staticmethod
    def _row_to_reminder(row: sqlite3.Row) -> ReminderEvent:
        return ReminderEvent(
            id=row["id"],
            patient_id=row["patient_id"],
            schedule_id=row["schedule_id"],
            scheduled_at_utc=datetime.fromisoformat(row["scheduled_at_utc"]),
            scheduled_local_time=row["scheduled_local_time"],
            status=ReminderStatus(row["status"]),
            acknowledged_at_utc=_iso_to_dt(row["acknowledged_at_utc"]),
            snoozed_until_utc=_iso_to_dt(row["snoozed_until_utc"]),
            unconfirmed_at_utc=_iso_to_dt(row["unconfirmed_at_utc"]),
            idempotency_key=row["idempotency_key"],
            updated_at_utc=datetime.fromisoformat(row["updated_at_utc"]),
        )
