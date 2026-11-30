"""Tests for WhatsApp caregiver escalation, idempotency, webhooks, and failure handling."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from caresaar_api.app import create_app
from caresaar_api.config.settings import Settings
from caresaar_api.repositories.consultation_repo import BackendStateRepository
from caresaar_api.services.extraction.llm_adapter import ExtractionInput, RawExtractionResult
from caresaar_api.services.notifications.whatsapp_adapter import WhatsAppCloudAdapter
from caresaar_api.services.storage.audio_storage import PrivateAudioStorage


class _OneMedLlm:
    async def extract(self, data: ExtractionInput) -> RawExtractionResult:
        return RawExtractionResult(
            raw_payload={
                "schema_version": "1.0",
                "language": "en-IN",
                "medications": [
                    {
                        "name": "Metformin",
                        "strength": "500 mg",
                        "formulation": "tablet",
                        "dose_instruction": "1 tablet",
                        "frequency": "once_daily",
                        "times": ["20:30"],
                        "food_instruction": "after_food",
                        "duration_days": 5,
                        "source_quotes": ["Metformin 500 mg at 8:30 PM"],
                        "confidence": 0.96,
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


def _setup(
    tmp_path: Path,
    wa_handler: object | None = None,
    *,
    app_env: str = "development",
    configured: bool = True,
) -> TestClient:
    settings = Settings(
        app_env=app_env,  # type: ignore[arg-type]
        auth_mode="dev_local",
        whatsapp_access_token="wa-secret-token" if configured else "",
        whatsapp_phone_number_id="1234567890" if configured else "",
        whatsapp_template_name="care_reminder_unconfirmed" if configured else "",
        whatsapp_template_language="en",
        whatsapp_webhook_verify_token="verify-me",
        whatsapp_app_secret="synthetic-signature-key",
    )
    transport = httpx.MockTransport(wa_handler) if wa_handler is not None else None  # type: ignore[arg-type]
    wa = WhatsAppCloudAdapter(settings=settings, transport=transport)
    app = create_app(
        settings=settings,
        repo=BackendStateRepository(tmp_path / "wa.db", reminder_clock=lambda: datetime(2026, 12, 2, tzinfo=UTC)),
        audio_storage=PrivateAudioStorage(tmp_path / "audio"),
        llm_provider=_OneMedLlm(),
        whatsapp_provider=wa,
    )
    return TestClient(app)


def _create_confirmed_schedule(client: TestClient, headers: dict[str, str]) -> tuple[str, str]:
    pid = client.post("/api/v1/patients", headers=headers, json={"display_name": "Ramesh"}).json()["id"]
    client.post(
        "/api/v1/caregivers",
        headers=headers,
        json={"patient_id": pid, "display_name": "DEMO caregiver", "phone_e164": "+12025550123",
              "whatsapp_opt_in_at": "2026-11-01T00:00:00Z"},
    )
    cid = client.post("/api/v1/consultations", headers=headers, json={"patient_id": pid}).json()["id"]
    client.patch(
        f"/api/v1/consultations/{cid}/transcript",
        headers=headers,
        json={"transcript_text": "Metformin 500 mg at 8:30 PM"},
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
                    "name": "Metformin",
                    "strength": "500 mg",
                    "formulation": "tablet",
                    "dose_instruction": "1 tablet",
                    "frequency": "once_daily",
                    "local_times": ["20:30"],
                    "food_instruction": "any",
                    "start_date": "2026-11-29",
                    "end_date": "2026-12-02",
                    "timezone": "Asia/Kolkata",
                }
            ],
        },
    ).json()
    return pid, conf["schedules"][0]["id"]


def _webhook(client: TestClient, status: str):
    body = json.dumps({"entry": [{"changes": [{"value": {"statuses": [
        {"id": "wamid.HBgM123", "status": status}
    ]}}]}]}).encode()
    signature = hmac.new(b"synthetic-signature-key", body, hashlib.sha256).hexdigest()
    return client.post("/api/v1/webhooks/whatsapp", content=body,
                       headers={"X-Hub-Signature-256": "sha256=" + signature})


def test_unconfirmed_escalation_idempotent_and_webhook_updates_delivery(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, object]] = []

    def wa_handler(req: httpx.Request) -> httpx.Response:
        sent_payloads.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(200, json={"messages": [{"id": "wamid.HBgM123"}]})

    client = _setup(tmp_path, wa_handler=wa_handler)
    headers = {"Authorization": "Bearer dev:owner-1"}
    pid, sched_id = _create_confirmed_schedule(client, headers)

    evt_id = "44444444-4444-4444-4444-444444444444"
    unconf_body = {
        "events": [
            {
                "event_id": evt_id,
                "patient_id": pid,
                "schedule_id": sched_id,
                "scheduled_at_utc": "2026-11-30T15:00:00Z",
                "scheduled_local_time": "2026-11-30T20:30:00+05:30",
                "status": "UNCONFIRMED",
                "unconfirmed_at": "2026-11-30T15:45:00Z",
                "idempotency_key": f"{sched_id}:2026-11-30T20:30:v1",
            }
        ]
    }
    res1 = client.post("/api/v1/reminder-events", headers=headers, json=unconf_body)
    assert res1.status_code == 200
    assert res1.json()["events"][0]["escalation_status"] == "SUBMITTED"
    assert len(sent_payloads) == 1
    assert sent_payloads[0]["to"] == "12025550123"
    assert sent_payloads[0]["template"]["name"] == "care_reminder_unconfirmed"  # type: ignore[index]

    # Duplicate retry sync MUST NOT send a second WhatsApp alert
    res2 = client.post("/api/v1/reminder-events", headers=headers, json=unconf_body)
    assert res2.status_code == 200
    assert len(sent_payloads) == 1

    # Before webhook callback, delivery_status must remain null (not falsely marked delivered)
    notifs_before = client.get(f"/api/v1/patients/{pid}/notifications", headers=headers).json()
    assert len(notifs_before) == 1
    assert notifs_before[0]["request_status"] == "ACCEPTED"
    assert notifs_before[0]["delivery_status"] is None

    # Meta webhook challenge + delivered status update
    challenge = client.get(
        "/api/v1/webhooks/whatsapp",
        params={"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "9988"},
    )
    assert challenge.status_code == 200
    assert challenge.text == "9988"

    assert client.post("/api/v1/webhooks/whatsapp", json={}).status_code == 403
    cb = _webhook(client, "delivered")
    assert cb.status_code == 200
    assert cb.json()["processed_statuses"] == 1

    notifs_after = client.get(f"/api/v1/patients/{pid}/notifications", headers=headers).json()
    assert notifs_after[0]["delivery_status"] == "delivered"
    assert _webhook(client, "read").status_code == 200
    assert _webhook(client, "sent").status_code == 200
    assert _webhook(client, "delivered").status_code == 200
    assert client.get(f"/api/v1/patients/{pid}/notifications", headers=headers).json()[0]["delivery_status"] == "read"


def test_acknowledged_never_escalates_and_failed_whatsapp_is_honest(tmp_path: Path) -> None:
    def fail_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"code": 131026, "message": "Invalid template"}})

    client = _setup(tmp_path / "f", wa_handler=fail_handler)
    headers = {"Authorization": "Bearer dev:owner-1"}
    pid, sched_id = _create_confirmed_schedule(client, headers)

    # ACKNOWLEDGED never escalates
    ack_res = client.post(
        "/api/v1/reminder-events",
        headers=headers,
        json={
            "events": [
                {
                    "event_id": "55555555-5555-5555-5555-555555555555",
                    "patient_id": pid,
                    "schedule_id": sched_id,
                    "scheduled_at_utc": "2026-11-30T15:00:00Z",
                    "scheduled_local_time": "2026-11-30T20:30:00+05:30",
                    "status": "ACKNOWLEDGED",
                    "acknowledged_at": "2026-11-30T15:02:00Z",
                    "idempotency_key": f"{sched_id}:ack",
                }
            ]
        },
    )
    assert ack_res.json()["events"][0]["escalation_status"] == "NONE"

    # Unconfirmed with rejected WhatsApp call records FAILED honestly
    unconf_res = client.post(
        "/api/v1/reminder-events",
        headers=headers,
        json={
            "events": [
                {
                    "event_id": "66666666-6666-6666-6666-666666666666",
                    "patient_id": pid,
                    "schedule_id": sched_id,
                    "scheduled_at_utc": "2026-11-29T15:00:00Z",
                    "scheduled_local_time": "2026-11-29T20:30:00+05:30",
                    "status": "UNCONFIRMED",
                    "unconfirmed_at": "2026-11-29T15:45:00Z",
                    "idempotency_key": f"{sched_id}:fail",
                }
            ]
        },
    )
    assert unconf_res.json()["events"][0]["escalation_status"] == "FAILED"
    test_err = client.post(
        "/api/v1/caregivers/whatsapp-test",
        headers=headers,
        json={"patient_id": pid},
    )
    assert test_err.status_code == 502


def test_concurrent_replay_reserves_before_meta_and_checks_patient(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    entered, release = Event(), Event()
    count = 0

    def delayed(_: httpx.Request) -> httpx.Response:
        nonlocal count
        count += 1
        entered.set()
        assert release.wait(timeout=8)
        return httpx.Response(200, json={"messages": [{"id": "mocked-concurrent"}]})

    client = _setup(tmp_path, delayed)
    owner = {"Authorization": "Bearer dev:owner"}
    pid, sid = _create_confirmed_schedule(client, owner)
    event = {
        "event_id": "44444444-4444-4444-4444-444444444444",
        "patient_id": pid,
        "schedule_id": sid,
        "scheduled_at_utc": "2026-11-29T15:00:00Z",
        "scheduled_local_time": "2026-11-29T20:30:00+05:30",
        "status": "UNCONFIRMED",
        "unconfirmed_at": "2026-11-29T15:45:00Z",
        "idempotency_key": f"{sid}:one",
    }

    def sync(body, headers):
        return client.post("/api/v1/reminder-events", json={"events": [body]}, headers=headers)

    assert sync(event, {"Authorization": "Bearer dev:stranger"}).status_code == 403
    assert sync({**event, "unconfirmed_at": "2026-11-29T15:44:59Z"}, owner).status_code == 409
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(sync, event, owner)
        try:
            assert entered.wait(timeout=5)
            replay = sync(event, owner)
            assert replay.status_code == 200
            pending = client.get(f"/api/v1/patients/{pid}/notifications", headers=owner).json()
            assert len(pending) == 1 and pending[0]["request_status"] == "PENDING"
        finally:
            release.set()
        assert first.result(timeout=5).status_code == 200
    assert count == 1
    other = {"Authorization": "Bearer dev:other"}
    pid_other, sid_other = _create_confirmed_schedule(client, other)
    collision = {**event, "patient_id": pid_other, "schedule_id": sid_other}
    assert sync(collision, other).status_code == 409
    assert count == 1


def test_saved_number_and_legacy_inferred_timestamp_do_not_confer_consent(tmp_path: Path) -> None:
    import sqlite3
    from contextlib import closing

    client = _setup(tmp_path, wa_handler=lambda _: pytest.fail("unexpected provider call"))
    owner = {"Authorization": "Bearer dev:owner"}
    pid, _ = _create_confirmed_schedule(client, owner)
    body = {"patient_id": pid, "display_name": "DEMO", "phone_e164": "+12025550123"}
    saved = client.post("/api/v1/caregivers", headers=owner, json=body).json()
    assert saved["whatsapp_opt_in_at"] is None
    # A secondary contact's opt-in cannot authorize sending to the primary.
    secondary = client.post(
        "/api/v1/caregivers",
        headers=owner,
        json={**body, "is_primary": False, "whatsapp_opt_in_at": "2026-11-01T00:00:00Z"},
    ).json()
    assert secondary["is_primary"] is False
    assert (
        client.post(
            "/api/v1/caregivers/whatsapp-test", headers=owner, json={"patient_id": pid}
        ).status_code
        == 409
    )
    legacy = tmp_path / "legacy.db"
    from caresaar_api.repositories.consultation_repo import _BACKEND_SCHEMA

    with closing(sqlite3.connect(legacy)) as db:
        db.executescript(_BACKEND_SCHEMA)
        db.execute("INSERT INTO patients VALUES ('p','u','DEMO','en','Asia/Kolkata','2026-01-01')")
        db.execute(
            "INSERT INTO caregivers VALUES ('g','p','u','DEMO','+12025550123',1,'2026-01-01','2026-01-01')"
        )
        db.commit()
    with closing(BackendStateRepository(legacy)) as repo:
        assert repo.get_primary_caregiver_internal("p").whatsapp_opt_in_at is None


def test_ambiguous_submission_is_never_automatically_retried(tmp_path: Path) -> None:
    requests_seen = 0

    def timeout(request: httpx.Request) -> httpx.Response:
        nonlocal requests_seen
        requests_seen += 1
        raise httpx.ReadTimeout("synthetic timeout", request=request)

    client = _setup(tmp_path, timeout)
    owner = {"Authorization": "Bearer dev:owner"}
    pid, sid = _create_confirmed_schedule(client, owner)
    body = {
        "events": [
            {
                "event_id": "44444444-4444-4444-4444-444444444444",
                "patient_id": pid,
                "schedule_id": sid,
                "scheduled_at_utc": "2026-11-29T15:00:00Z",
                "scheduled_local_time": "2026-11-29T20:30:00+05:30",
                "status": "UNCONFIRMED",
                "unconfirmed_at": "2026-11-29T15:45:00Z",
                "idempotency_key": f"{sid}:one",
            }
        ]
    }
    for _ in range(2):
        assert client.post("/api/v1/reminder-events", headers=owner, json=body).status_code == 200
    attempts = client.get(f"/api/v1/patients/{pid}/notifications", headers=owner).json()
    assert len(attempts) == requests_seen == 1
    assert attempts[0]["request_status"] == "PENDING"
    assert attempts[0]["error_code"] == "whatsapp_timeout"
    assert attempts[0]["delivery_status"] is None
