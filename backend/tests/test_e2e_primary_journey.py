"""End-to-end tests exercising the full primary Caresaar journey across client and backend."""

from __future__ import annotations

import base64
import json
import struct
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from caresaar.audio.playback.player import OfflineReminderAudioManager, PlaybackSource
from caresaar.audio.recording.recorder import ForegroundAudioRecorder
from caresaar.audio.upload.uploader import ConsultationUploadCoordinator
from caresaar.core.error.errors import ClientError, ErrorKind
from caresaar.core.network.api_client import CaresaarApiClient
from caresaar.data.local.database import LocalDatabase
from caresaar.domain.model.models import PatientProfile, ReminderStatus
from caresaar.feature.caregiver.presenter import CaregiverPresenter
from caresaar.feature.medicines.presenter import MedicinesPresenter
from caresaar.feature.onboarding.presenter import PatientSetupPresenter
from caresaar.feature.prescriptionreview.presenter import (
    CandidateDecision,
    PrescriptionReviewPresenter,
)
from caresaar.feature.recording.presenter import RecordingPresenter
from caresaar.feature.reminders.presenter import ReminderExperiencePresenter
from caresaar.feature.transcript.presenter import TranscriptPresenter
from caresaar.scheduling.alarm.scheduler import InMemoryAlarmBackend, LocalAlarmCoordinator
from caresaar.scheduling.worker.sync_worker import ReminderSyncWorker
from fastapi.testclient import TestClient

from caresaar_api.app import create_app
from caresaar_api.config.settings import Settings
from caresaar_api.repositories.consultation_repo import BackendStateRepository
from caresaar_api.services.extraction.llm_adapter import ExtractionInput, RawExtractionResult
from caresaar_api.services.notifications.whatsapp_adapter import WhatsAppCloudAdapter
from caresaar_api.services.speech.google_tts_adapter import GoogleTtsAdapter
from caresaar_api.services.storage.audio_storage import PrivateAudioStorage
from caresaar_api.services.supabase_auth import SupabaseAuth, get_supabase_auth
from caresaar_api.services.transcription.google_stt_adapter import GoogleSttAdapter


class _FakeMic:
    def start(self, sample_rate_hz: int, channels: int) -> None:
        pass

    def read_pcm_frames(self) -> bytes:
        return struct.pack("<" + "h" * 1600, *([50] * 1600))

    def stop_and_release(self) -> None:
        pass


class _FakePlayback:
    def __init__(self) -> None:
        self.played: list[Path] = []

    def play_file(self, path: Path) -> None:
        self.played.append(path)

    def speak_system_tts(self, text: str, language: str) -> bool:
        return False

    def stop_and_release(self) -> None:
        pass


class _E2ELlm:
    async def extract(self, data: ExtractionInput) -> RawExtractionResult:
        assert "do din" in data.transcript_text
        return RawExtractionResult(
            raw_payload={
                "schema_version": "1.0",
                "language": "hi-IN",
                "medications": [
                    {
                        "name": "Metformin",
                        "strength": "500 mg",
                        "formulation": "tablet",
                        "dose_instruction": None,
                        "frequency": "once_daily",
                        "times": ["20:30"],
                        "food_instruction": "after_food",
                        "duration_days": 2,
                        "source_quotes": ["Metformin 500 mg tablet raat ko khane ke baad"],
                        "confidence": 0.93,
                        "needs_review": True,
                        "missing_fields": ["dose_instruction"],
                    }
                ],
                "appointments": [],
                "tests": [],
                "lifestyle_instructions": [],
                "global_warnings": [],
            },
            provider_name="gemini",
            model_name="gemini-2.5-flash",
        )


class _TestClientBridgeTransport(httpx.BaseTransport):
    """Bridges synchronous client `CaresaarApiClient` directly to FastAPI `TestClient`."""

    def __init__(self, test_client: TestClient) -> None:
        self._tc = test_client

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body_bytes = request.read()
        resp = self._tc.request(
            method=request.method,
            url=str(request.url.raw_path.decode("ascii")),
            headers=dict(request.headers),
            content=body_bytes,
        )
        return httpx.Response(
            status_code=resp.status_code,
            headers=resp.headers,
            content=resp.content,
        )


def test_phone_sign_in_and_profile_setup_use_the_authenticated_patient_id(tmp_path: Path) -> None:
    password = " synthetic-password "
    users = {
        "patient@example.test": "3f8f7269-1dd0-471e-bef0-1dfded41ab86",
        "other@example.test": "ae7522da-e6f9-428f-8aa4-4537fbbcd0aa",
    }
    tokens = {f"test-access-{index}": user_id for index, user_id in enumerate(users.values())}

    def supabase(request: httpx.Request) -> httpx.Response:
        assert request.headers["apikey"] == "synthetic-publishable-key"
        if request.url.path == "/auth/v1/token":
            assert request.url.params["grant_type"] == "password"
            data = json.loads(request.content)
            if data["password"] != password or data["email"] not in users:
                return httpx.Response(400, json={"msg": "Synthetic provider rejection"})
            user_id = users[data["email"]]
            token = next(key for key, value in tokens.items() if value == user_id)
            return httpx.Response(
                200,
                json={
                    "access_token": token,
                    "user": {"id": user_id, "role": "authenticated"},
                },
            )
        assert request.url.path == "/auth/v1/user"
        token = request.headers["Authorization"].removeprefix("Bearer ")
        if token not in tokens:
            return httpx.Response(401, json={"msg": "Synthetic invalid token"})
        return httpx.Response(200, json={"id": tokens[token], "role": "authenticated"})

    settings = Settings(
        auth_mode="supabase",
        supabase_url="https://example.test",
        supabase_anon_key="synthetic-publishable-key",
    )
    app = create_app(
        settings=settings,
        repo=BackendStateRepository(tmp_path / "backend.db"),
        audio_storage=PrivateAudioStorage(tmp_path / "audio"),
    )
    provider = SupabaseAuth(settings, transport=httpx.MockTransport(supabase))
    app.dependency_overrides[get_supabase_auth] = lambda: provider
    test_client = TestClient(app)
    api = CaresaarApiClient(
        base_url="https://phone-backend.example.test",
        transport=_TestClientBridgeTransport(test_client),
    )
    phone = PatientSetupPresenter(api, tmp_path / "phone")

    assert test_client.get("/api/v1/patients/me").status_code == 401
    with pytest.raises(ClientError) as bad_login:
        phone.sign_in("patient@example.test", "incorrect-password")
    assert bad_login.value.kind == ErrorKind.UNAUTHORIZED
    assert not phone.signed_in

    assert phone.sign_in("patient@example.test", password) is None
    created = phone.set_up_profile("Test patient", "hi")
    assert created.patient is not None
    patient_id = created.patient.id
    assert created.patient.preferred_language == "hi"
    assert api.create_consultation(patient_id).patient_id == patient_id
    retried = phone.set_up_profile("Retry should preserve the original profile", "en")
    assert retried.patient is not None
    assert retried.patient.id == patient_id
    assert retried.patient.display_name == "Test patient"

    phone.sign_out()
    assert phone.sign_in("other@example.test", password) is None
    with pytest.raises(ClientError) as forbidden:
        api.create_consultation(patient_id)
    assert forbidden.value.kind == ErrorKind.UNAUTHORIZED
    phone.sign_out()

    restored = phone.sign_in("patient@example.test", password)
    assert restored is not None and restored.patient is not None
    assert restored.patient.id == patient_id
    cache = next((tmp_path / "phone").rglob("caresaar_local.db"))
    assert cache.parent.name == users["patient@example.test"]


@pytest.mark.parametrize("confirm_email", [True, False])
@pytest.mark.parametrize(
    "redirect_url", ["", "https://phone-backend.example.test/api/v1/auth/confirmed"]
)
def test_phone_sign_up_respects_supabase_email_confirmation(
    tmp_path: Path, confirm_email: bool, redirect_url: str
) -> None:
    user = {"id": "908c5f6b-ac5f-4a8f-9427-13117b4e92cc", "role": "authenticated"}
    creds = {"email": "new-patient@example.test", "password": " synthetic-password "}
    signed_in = {"access_token": "synthetic-access-token", "user": user}
    auth_paths: list[str] = []

    def supabase(request: httpx.Request) -> httpx.Response:
        auth_paths.append(request.url.path)
        if request.url.path == "/auth/v1/signup":
            assert json.loads(request.content) == creds
            assert dict(request.url.params) == ({"redirect_to": redirect_url} if redirect_url else {})
            return httpx.Response(200, json=user if confirm_email else signed_in)
        if request.url.path == "/auth/v1/token":
            assert json.loads(request.content) == creds
            return httpx.Response(200, json=signed_in)
        assert request.url.path == "/auth/v1/user"
        assert request.headers["Authorization"] == "Bearer synthetic-access-token"
        return httpx.Response(200, json=user)

    settings = Settings(
        auth_mode="supabase",
        supabase_url="https://example.test",
        supabase_anon_key="synthetic-publishable-key",
        supabase_auth_redirect_url=redirect_url,
    )
    app = create_app(
        settings=settings,
        repo=BackendStateRepository(tmp_path / "backend.db"),
        audio_storage=PrivateAudioStorage(tmp_path / "audio"),
    )
    auth = SupabaseAuth(settings, transport=httpx.MockTransport(supabase))
    app.dependency_overrides[get_supabase_auth] = lambda: auth
    api = CaresaarApiClient(
        base_url="https://phone-backend.example.test",
        transport=_TestClientBridgeTransport(TestClient(app)),
    )
    phone = PatientSetupPresenter(api, tmp_path / "phone")

    assert phone.sign_up(**creds) is None
    assert phone.signed_in is not confirm_email
    if confirm_email:
        assert auth_paths == ["/auth/v1/signup"]
        with pytest.raises(ClientError) as rejected:
            phone.set_up_profile("Test patient", "en")
        assert rejected.value.kind == ErrorKind.UNAUTHORIZED
        assert phone.sign_in(**creds) is None
    created = phone.set_up_profile("Test patient", "en")
    assert created.patient is not None
    assert api.get_primary_patient() is not None


def test_full_end_to_end_journey_ack_and_unconfirmed_escalation(tmp_path: Path) -> None:
    wa_requests: list[bytes] = []

    def stt_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "languageCode": "hi-IN",
                        "alternatives": [
                            {"transcript": "Metformin 500 mg raat ko khane ke baad."}
                        ],
                    }
                ]
            },
        )

    def tts_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"audioContent": base64.b64encode(b"ID3-MP3-CLIP").decode("ascii")},
        )

    def wa_handler(req: httpx.Request) -> httpx.Response:
        wa_requests.append(req.content)
        return httpx.Response(200, json={"messages": [{"id": "wamid.E2E1"}]})

    settings = Settings(
        app_env="development",
        auth_mode="dev_local",
        google_cloud_project_id="synthetic-gcp-project",
        medicine_search_provider="DEMO",
        whatsapp_access_token="tok",
        whatsapp_phone_number_id="12345",
        whatsapp_template_name="care_unconfirmed",
    )
    app = create_app(
        settings=settings,
        repo=BackendStateRepository(tmp_path / "backend.db", reminder_clock=lambda: datetime(2026, 12, 3, tzinfo=UTC)),
        audio_storage=PrivateAudioStorage(tmp_path / "audio"),
        stt_provider=GoogleSttAdapter(
            settings, transport=httpx.MockTransport(stt_handler), access_token_override="t"
        ),
        llm_provider=_E2ELlm(),
        tts_provider=GoogleTtsAdapter(
            settings, transport=httpx.MockTransport(tts_handler), access_token_override="t"
        ),
        whatsapp_provider=WhatsAppCloudAdapter(
            settings, transport=httpx.MockTransport(wa_handler)
        ),
    )

    tc = TestClient(app)
    api = CaresaarApiClient(
        base_url="http://testserver",
        bearer_token="dev:e2e-user-1",
        transport=_TestClientBridgeTransport(tc),
    )
    db = LocalDatabase(tmp_path / "client.db")

    try:
        # 1. Create patient + primary caregiver
        remote_patient = api.create_patient("Ramesh Sharma", "hi", "Asia/Kolkata")
        db.upsert_patient(
            PatientProfile(
                id=remote_patient.id,
                display_name=remote_patient.display_name,
                preferred_language="hi",
                timezone="Asia/Kolkata",
            )
        )
        cg_presenter = CaregiverPresenter(db, api)
        cg_state = cg_presenter.save_primary_caregiver(
            patient_id=remote_patient.id,
            display_name="Ananya Sharma",
            phone_e164="+12025550123",
            whatsapp_opt_in=True,
        )
        assert cg_state.error_message is None

        # 2. Explicit foreground recording + upload + STT
        recorder = ForegroundAudioRecorder(tmp_path / "rec", capture_source=_FakeMic())
        uploader = ConsultationUploadCoordinator(api)
        rec_presenter = RecordingPresenter(recorder, uploader)
        rec_presenter.state.mic_permission_granted = True
        rec_presenter.state.consent_confirmed = True
        rec_presenter.start(foreground_active=True)
        recorder.capture_step()
        rec_presenter.stop()
        transcript = rec_presenter.submit_recording(remote_patient.id, "hi-IN")
        assert transcript is not None

        # 3. Edit transcript before extraction
        tr_presenter = TranscriptPresenter(api)
        tr_presenter.apply_remote_transcript(transcript)
        edited = tr_presenter.save_edited_transcript(
            transcript.consultation_id,
            "Metformin 500 mg tablet raat ko khane ke baad 20:30 par do din leni hai.",
        )
        assert edited.edited_by_user is True
        stored = app.state.repo.get_consultation_for_actor(transcript.consultation_id, "e2e-user-1")
        assert stored.original_transcript_text == transcript.transcript_text
        assert stored.transcript_text == edited.transcript_text

        # 4. Extract + enrich + human review & confirm
        rev_presenter = PrescriptionReviewPresenter(api, db)
        rev_state = rev_presenter.run_extraction(transcript.consultation_id)
        assert len(rev_state.candidates) == 1
        assert rev_state.candidates[0].needs_review is True
        assert rev_state.candidates[0].duration_days == 2
        assert rev_state.candidates[0].source_quotes == ["Metformin 500 mg tablet raat ko khane ke baad"]

        med_presenter = MedicinesPresenter(api)
        med_search = med_presenter.search("Metformin", "500 mg", "tablet")
        assert med_search.is_demo is True
        assert len(med_search.candidates) == 1

        cand_id = rev_state.candidates[0].id
        rev_presenter.edit_candidate(
            cand_id, start_date="2026-11-30", end_date="2026-12-01",
            decision=CandidateDecision.ACCEPTED,
        )
        assert rev_presenter.confirm_and_activate(confirmed_by="Ananya Sharma") is None
        assert db.list_active_schedules(remote_patient.id) == []
        rev_presenter.edit_candidate(cand_id, dose_instruction="1 tablet")
        confirm_res = rev_presenter.confirm_and_activate(confirmed_by="Ananya Sharma")
        assert confirm_res is not None
        sched_id = confirm_res.schedules[0].id
        [local_schedule] = db.list_active_schedules(remote_patient.id)
        assert local_schedule.id == sched_id
        assert local_schedule.local_times == ("20:30",)
        assert local_schedule.start_date == date(2026, 11, 30)
        assert local_schedule.end_date == date(2026, 12, 1)

        # 5. Schedule through the approved last day + prefetch offline TTS
        alarms = LocalAlarmCoordinator(db, InMemoryAlarmBackend())
        start_utc = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
        events = alarms.schedule_for_patient(remote_patient.id, from_utc=start_utc, horizon_days=6)
        assert [event.scheduled_local_time for event in events] == [
            "2026-11-30T20:30:00+05:30", "2026-12-01T20:30:00+05:30",
        ]
        payload = db.get_reminder_payload(events[0].id)
        assert payload is not None and payload["dose_instruction"] == "1 tablet"

        playback = _FakePlayback()
        audio_mgr = OfflineReminderAudioManager(db, tmp_path / "tts", playback_backend=playback)
        cached_file = audio_mgr.prefetch_schedule_audio(
            api,
            schedule_id=sched_id,
            local_time="20:30",
            language="hi-IN",
        )
        assert cached_file is not None

        # 6. Fire Day 1 reminder offline -> play cached TTS -> tap Medicine Taken -> sync
        rem_presenter = ReminderExperiencePresenter(db, audio_mgr)
        card = rem_presenter.open_due_reminder(events[0].id, language="hi", autoplay=True)
        assert card is not None
        assert card.playback.source == PlaybackSource.CACHED_CLOUD_TTS
        acked = rem_presenter.mark_medicine_taken(events[0].id, at_utc=events[0].scheduled_at_utc)
        assert acked.status == ReminderStatus.ACKNOWLEDGED

        worker = ReminderSyncWorker(db, api)
        sync1 = worker.sync_pending()
        assert sync1.synced == 1
        assert len(wa_requests) == 0

        # 7. Day 2 stays unacknowledged past grace -> UNCONFIRMED -> sync triggers 1 WhatsApp alert
        overdue = worker.evaluate_overdue_events(
            remote_patient.id,
            now_utc=events[1].scheduled_at_utc + timedelta(minutes=60),
        )
        assert len(overdue) == 1
        assert overdue[0].status == ReminderStatus.UNCONFIRMED

        sync2 = worker.sync_pending()
        assert sync2.synced == 1
        assert len(wa_requests) == 1

        notifs = cg_presenter.refresh_notifications(remote_patient.id).attempts
        assert len(notifs) == 1
        assert notifs[0].request_status == "ACCEPTED"
        assert notifs[0].delivery_status is None
    finally:
        db.close()


@pytest.mark.parametrize(
    "action, opt_in, configured, calls, display",
    [
        ("snooze", True, True, 1, "Mocked · Alert submitted"),
        ("taken_after_deadline", True, True, 0, "Medicine Taken recorded"),
        ("pending", False, True, 0, "WhatsApp opt-in is missing"),
        ("pending", True, False, 0, "Missing access token, sender ID, approved template"),
    ],
)
def test_demo_overdue_offline_reconnect_and_replay(
    tmp_path: Path, action: str, opt_in: bool, configured: bool, calls: int, display: str
) -> None:
    from contextlib import closing

    from caresaar.feature.reminders.demo import DemoReminder, draft_due_time

    clock = datetime(2026, 11, 28, 8, tzinfo=UTC)
    due = draft_due_time(clock)
    settings = Settings(
        app_env="development",
        auth_mode="dev_local",
        whatsapp_access_token="fixture" if configured else "",
        whatsapp_phone_number_id="fixture" if configured else "",
        whatsapp_template_name="demo_unconfirmed" if configured else "",
    )
    send_count = 0

    def meta(request: httpx.Request) -> httpx.Response:
        nonlocal send_count
        send_count += 1
        payload = json.loads(request.content)
        assert (
            "unconfirmed" in payload["template"]["components"][0]["parameters"][0]["text"].lower()
        )
        return httpx.Response(200, json={"messages": [{"id": "mocked-provider-receipt"}]})

    repo = BackendStateRepository(tmp_path / "remote.db", reminder_clock=lambda: clock)
    app = create_app(
        settings=settings,
        repo=repo,
        audio_storage=PrivateAudioStorage(tmp_path / "audio"),
        whatsapp_provider=WhatsAppCloudAdapter(settings, httpx.MockTransport(meta)),
    )
    bridge = _TestClientBridgeTransport(TestClient(app))
    online = True
    sent_events = []

    def link(request: httpx.Request) -> httpx.Response:
        if not online:
            raise httpx.ConnectError("offline", request=request)
        if request.url.path.endswith("/reminder-events"):
            sent_events.append(json.loads(request.content)["events"])
        return bridge.handle_request(request)

    api = CaresaarApiClient(transport=httpx.MockTransport(link))
    with closing(DemoReminder(tmp_path)) as demo:
        event = demo.approve(due, clock)
        binding = demo.bind_alert(api)
        if opt_in:
            api.register_caregiver(
                str(binding.patient_id), "DEMO caregiver", "+12025550123", whatsapp_opt_in_at=clock
            )
        else:
            api.register_caregiver(str(binding.patient_id), "DEMO caregiver", "+12025550123")
        online = False
        if action == "snooze":
            # Snooze just before the original deadline. It shifts from +45 to +60.
            snoozed = demo.snooze(event.id, due + timedelta(minutes=44))
            assert demo.evaluate_alert(due + timedelta(minutes=45)) == snoozed
            clock = due + timedelta(minutes=60)
        else:
            assert demo.evaluate_alert(due + timedelta(minutes=44)) == event
            clock = due + timedelta(minutes=45)
        with pytest.raises(ClientError) as failure:
            demo.sync_alert(api, now=clock)
        assert failure.value.kind == ErrorKind.NETWORK_UNAVAILABLE
        assert demo.occurrence().status == ReminderStatus.UNCONFIRMED
        assert send_count == 0
        if action == "taken_after_deadline":
            demo.acknowledge(event.id, clock)
    with closing(DemoReminder(tmp_path)) as reopened:
        online = True
        assert display in reopened.sync_alert(api, now=clock)
        assert len(sent_events) == 1
        attempts = api.list_notifications(str(binding.patient_id))
        assert len(attempts) == (0 if action == "taken_after_deadline" else 1)
        if calls:
            assert attempts[0].mocked and attempts[0].request_status == "ACCEPTED"
            assert attempts[0].delivery_status is None
        replay = sent_events[0]
        assert display in reopened.sync_alert(api, now=clock)
        assert len(sent_events) == 1  # The handset outbox is empty.
        api.sync_reminder_events(replay)  # Simulate losing a successful HTTP response.
        assert api.list_notifications(str(binding.patient_id)) == attempts
        assert send_count == calls
