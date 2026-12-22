"""Tests for backend schedule retrieval, idempotent reminder sync, and Supabase adapter."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from caresaar_api.app import create_app
from caresaar_api.config.settings import Settings
from caresaar_api.repositories.consultation_repo import BackendStateRepository
from caresaar_api.services.extraction.llm_adapter import (
    ExtractionInput,
    RawExtractionResult,
)
from caresaar_api.services.storage.audio_storage import PrivateAudioStorage
from caresaar_api.services.storage.supabase_sync import SupabaseCloudSyncAdapter


class _OneMedLlm:
    async def extract(self, data: ExtractionInput) -> RawExtractionResult:
        return RawExtractionResult(
            raw_payload={
                "schema_version": "1.0",
                "language": "en-IN",
                "medications": [
                    {
                        "name": "Amlong",
                        "strength": "5 mg",
                        "formulation": "tablet",
                        "dose_instruction": "1 tablet",
                        "frequency": "once_daily",
                        "times": ["08:00"],
                        "food_instruction": "after_food",
                        "duration_days": 30,
                        "source_quotes": ["Take Amlong 5 mg daily at 8 am."],
                        "confidence": 0.95,
                        "needs_review": False,
                        "missing_fields": [],
                    }
                ],
                "appointments": [],
                "tests": [],
                "lifestyle_instructions": [],
                "global_warnings": [],
            },
            provider_name="stub",
            model_name="stub",
        )


def test_schedule_retrieval_and_conflict_safe_reminder_sync(tmp_path: Path) -> None:
    supabase_rows: dict[str, dict[str, dict]] = {}
    should_fail = True

    def sb_handler(req: httpx.Request) -> httpx.Response:
        table = req.url.path.rsplit("/", 1)[-1]
        assert req.headers["apikey"] == "sb_secret_synthetic"
        assert "authorization" not in req.headers
        if table == "medication_schedules" and should_fail:
            return httpx.Response(503)
        for row in json.loads(req.content):
            for column, parent in (
                ("patient_id", "patients"), ("consultation_id", "consultations"),
                ("prescription_id", "prescriptions"), ("medication_id", "medications"),
                ("schedule_id", "medication_schedules"), ("reminder_event_id", "reminder_events"),
            ):
                if column in row:
                    assert row[column] in supabase_rows[parent]
            supabase_rows.setdefault(table, {})[row["id"]] = row
        return httpx.Response(201)

    settings = Settings(
        app_env="development",
        auth_mode="dev_local",
        supabase_url="https://example.supabase.co",
        supabase_service_role_key="sb_secret_synthetic",
    )
    sb_adapter = SupabaseCloudSyncAdapter(
        settings=settings,
        transport=httpx.MockTransport(sb_handler),
    )
    repo = BackendStateRepository(tmp_path / "sync.db", reminder_clock=lambda: datetime(2026, 12, 2, tzinfo=UTC))
    app = create_app(
        settings=settings,
        repo=repo,
        audio_storage=PrivateAudioStorage(tmp_path / "audio"),
        llm_provider=_OneMedLlm(),
        supabase_sync=sb_adapter,
    )
    client = TestClient(app)
    headers = {"Authorization": "Bearer dev:a1210000-0000-4000-8000-000000000001"}
    other_headers = {"Authorization": "Bearer dev:other-2"}

    pid = client.post("/api/v1/patients", headers=headers, json={"display_name": "Ramesh"}).json()["id"]
    cid = client.post("/api/v1/consultations", headers=headers, json={"patient_id": pid}).json()["id"]
    client.patch(
        f"/api/v1/consultations/{cid}/transcript",
        headers=headers,
        json={"transcript_text": "Take Amlong 5 mg daily at 8 am."},
    )
    ext = client.post(f"/api/v1/consultations/{cid}/extract", headers=headers).json()
    conf = client.post(
        f"/api/v1/prescriptions/{ext['prescription_id']}/confirm",
        headers=headers,
        json={
            "confirmed_by": "Ananya",
            "medications": [
                {
                    "medication_id": ext["medications"][0]["id"],
                    "name": "Amlong",
                    "strength": "5 mg",
                    "formulation": "tablet",
                    "dose_instruction": "1 tablet",
                    "frequency": "once_daily",
                    "local_times": ["08:00"],
                    "food_instruction": "any",
                    "start_date": "2026-11-29",
                    "end_date": "2026-12-02",
                    "timezone": "Asia/Kolkata",
                }
            ],
        },
    ).json()
    sched_id = conf["schedules"][0]["id"]
    with sqlite3.connect(tmp_path / "sync.db") as connection:
        assert connection.execute("SELECT entity_id FROM cloud_sync_queue").fetchone()[0] == sched_id
    asyncio.run(sb_adapter.drain(repo))
    assert "medication_schedules" not in supabase_rows
    assert "transcript_text" not in supabase_rows["consultations"][cid]
    should_fail = False
    # Release the retry delay with an isolated database clock value and reopen after a restart.
    with sqlite3.connect(tmp_path / "sync.db") as connection:
        connection.execute("UPDATE cloud_sync_queue SET retry_at = ''")
    with closing(BackendStateRepository(tmp_path / "sync.db")) as restarted:
        asyncio.run(sb_adapter.drain(restarted))
        assert not restarted.pending_cloud_sync()
    assert supabase_rows["medication_schedules"][sched_id]["local_times"] == ["08:00"]

    # Forbidden user cannot read schedule
    assert client.get(f"/api/v1/patients/{pid}/schedule", headers=other_headers).status_code == 403

    sched_res = client.get(f"/api/v1/patients/{pid}/schedule", headers=headers)
    assert sched_res.status_code == 200
    assert len(sched_res.json()["schedules"]) == 1

    # Sync ACKNOWLEDGED event
    evt_id = "22222222-2222-2222-2222-222222222222"
    ack_payload = {
        "events": [
            {
                "event_id": evt_id,
                "patient_id": pid,
                "schedule_id": sched_id,
                "scheduled_at_utc": "2026-11-30T02:30:00Z",
                "scheduled_local_time": "2026-11-30T08:00:00+05:30",
                "status": "ACKNOWLEDGED",
                "acknowledged_at": datetime(2026, 11, 30, 2, 35, tzinfo=UTC).isoformat(),
                "idempotency_key": f"{sched_id}:2026-11-30T08:00:v1",
            }
        ]
    }
    sync_1 = client.post("/api/v1/reminder-events", headers=headers, json=ack_payload)
    assert sync_1.status_code == 200
    assert sync_1.json()["events"][0]["status"] == "ACKNOWLEDGED"
    assert "reminder_events" not in supabase_rows

    # Stale PENDING sync must NOT overwrite ACKNOWLEDGED
    stale_payload = {
        "events": [
            {
                "event_id": evt_id,
                "patient_id": pid,
                "schedule_id": sched_id,
                "scheduled_at_utc": "2026-11-30T02:30:00Z",
                "scheduled_local_time": "2026-11-30T08:00:00+05:30",
                "status": "PENDING",
                "idempotency_key": f"{sched_id}:2026-11-30T08:00:v1",
            }
        ]
    }
    sync_2 = client.post("/api/v1/reminder-events", headers=headers, json=stale_payload)
    assert sync_2.status_code == 200
    assert sync_2.json()["events"][0]["status"] == "ACKNOWLEDGED"

    # An overdue event without a primary caregiver records the unavailable reason.
    unconf_id = "33333333-3333-3333-3333-333333333333"
    unconf_res = client.post(
        "/api/v1/reminder-events",
        headers=headers,
        json={
            "events": [
                {
                    "event_id": unconf_id,
                    "patient_id": pid,
                    "schedule_id": sched_id,
                    "scheduled_at_utc": "2026-11-29T02:30:00Z",
                    "scheduled_local_time": "2026-11-29T08:00:00+05:30",
                    "status": "UNCONFIRMED",
                    "unconfirmed_at": "2026-11-29T03:15:00Z",
                    "idempotency_key": f"{sched_id}:2026-11-29T08:00:v1",
                }
            ]
        },
    )
    assert unconf_res.status_code == 200
    assert unconf_res.json()["events"][0]["escalation_status"] == "FAILED"
    assert client.get(f"/api/v1/patients/{pid}/notifications", headers=headers).json()[0]["error_code"] == "no_primary_caregiver"
    asyncio.run(sb_adapter.drain(repo))
    assert supabase_rows["reminder_events"][evt_id]["status"] == "ACKNOWLEDGED"
    assert supabase_rows["reminder_events"][unconf_id]["escalation_status"] == "FAILED"


@pytest.mark.anyio
async def test_supabase_sync_unconfigured_returns_false() -> None:
    adapter = SupabaseCloudSyncAdapter(Settings(supabase_url="", supabase_service_role_key=""))
    assert await adapter.upsert_rows("reminder_events", [{"id": "1"}]) is False
