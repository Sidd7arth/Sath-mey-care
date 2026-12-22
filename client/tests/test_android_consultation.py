"""Regression tests for the Android consultation screen and native recorder boundary."""

import asyncio
import json
import wave
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from inspect import signature
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import flet as ft
import httpx
import pytest
from flet_audio_recorder import AudioEncoder, AudioRecorder

from caresaar.audio.recording.android_recorder import AndroidWavRecorder
from caresaar.core.error.errors import ClientError, ErrorKind
from caresaar.core.network.api_client import CaresaarApiClient, RemoteTranscript
from caresaar.data.local.database import LocalDatabase
from caresaar.domain.model.models import ConfirmedMedication, MedicationSchedule, PatientProfile
from caresaar.feature.home import android_view as home
from caresaar.feature.recording.android_view import AndroidConsultationView
from caresaar.feature.reminders.patient_view import AndroidPatientReminders
from caresaar.scheduling.alarm.android import AndroidAlarmService


def _native_recorder() -> Mock:
    native = Mock(spec=AudioRecorder)
    native.has_permission.return_value = True

    def write_wav(*, output_path: str, configuration: object) -> bool:
        assert configuration.encoder == AudioEncoder.WAV
        assert configuration.channels == 1
        assert configuration.sample_rate == 16000
        with wave.open(output_path, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b"\x01\x00" * 1600)
        return True

    native.start_recording.side_effect = write_wav
    return native


async def _tap(view: AndroidConsultationView, label: str) -> None:
    button = next(
        item for item in view.control.controls
        if isinstance(item, ft.FilledButton) and item.content == label
    )
    assert button.on_click is not None and not button.disabled
    await button.on_click(ft.Event(control=button, name="click"))


def test_recording_lifecycle_cancels_capture_without_upload(tmp_path: Path) -> None:
    async def run() -> None:
        page = Mock(spec=ft.Page)
        api = Mock(spec=CaresaarApiClient)
        native = _native_recorder()
        view = AndroidConsultationView(
            page, api, AndroidWavRecorder(native, tmp_path), "patient", "en", Mock(), Mock()
        )

        async def grant_permission() -> bool:
            await view.on_lifecycle(ft.AppLifecycleStateChangeEvent(
                control=page, name="app_lifecycle_state_change", state=ft.AppLifecycleState.INACTIVE
            ))
            return True

        native.has_permission.side_effect = grant_permission
        consent = next(item for item in view.control.controls if isinstance(item, ft.Checkbox))
        start = next(item for item in view.control.controls if isinstance(item, ft.FilledButton))
        assert start.disabled
        assert not native.has_permission.await_count
        consent.value = True
        assert consent.on_change is not None
        consent.on_change(ft.Event(control=consent, name="change"))
        await _tap(view, "Start Recording")
        assert len(list(tmp_path.glob("*.wav"))) == 1
        await view.on_lifecycle(ft.AppLifecycleStateChangeEvent(
            control=page, name="app_lifecycle_state_change", state=ft.AppLifecycleState.HIDE
        ))
        native.cancel_recording.assert_awaited_once()
        assert not list(tmp_path.glob("*.wav"))
        api.create_consultation.assert_not_called()

    asyncio.run(run())


def test_manual_transcript_after_stt_failure_uses_same_consultation(tmp_path: Path) -> None:
    async def run() -> None:
        page = Mock(spec=ft.Page)
        api = Mock(spec=CaresaarApiClient)
        api.create_consultation.return_value.id = "consultation"
        api.transcribe_consultation.side_effect = ClientError(ErrorKind.UNAVAILABLE, "No STT")
        api.update_transcript.return_value = RemoteTranscript(
            consultation_id="consultation", patient_id="patient", transcription_status="SUCCEEDED",
            transcript_text="Synthetic visit notes", edited_by_user=True, updated_at=datetime.now(UTC),
        )
        native = _native_recorder()
        reviewed = AsyncMock()
        view = AndroidConsultationView(
            page, api, AndroidWavRecorder(native, tmp_path), "patient", "en", Mock(), Mock(), reviewed
        )
        consent = next(item for item in view.control.controls if isinstance(item, ft.Checkbox))
        consent.value = True
        assert consent.on_change is not None
        consent.on_change(ft.Event(control=consent, name="change"))
        await _tap(view, "Start Recording")
        await _tap(view, "Stop Recording")
        await _tap(view, "Upload & Transcribe")
        api.upload_consultation_audio.assert_called_once()
        assert api.upload_consultation_audio.call_args.kwargs["mime_type"] == "audio/wav"
        await _tap(view, "Retry Transcription")
        api.upload_consultation_audio.assert_called_once()
        await _tap(view, "Enter transcript manually")
        assert not list(tmp_path.glob("*.wav"))
        transcript = next(item for item in view.control.controls if isinstance(item, ft.TextField))
        transcript.value = "Synthetic visit notes"
        await _tap(view, "Save Transcript")
        api.create_consultation.assert_called_once()
        creation = api.create_consultation.call_args.kwargs
        assert creation["patient_id"] == "patient" and creation["language_hint"] == "en-IN"
        assert creation["request_id"].version == 4
        api.update_transcript.assert_called_once_with("consultation", "Synthetic visit notes")
        reviewed.assert_not_awaited()
        await _tap(view, "Review Medicines")
        reviewed.assert_awaited_once_with("consultation")

    asyncio.run(run())


def test_android_restores_rotated_login_and_reopens_saved_transcripts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = "e370e268-bd30-4e18-b956-b8acd9b66882"
    patient_id = "d3045bb4-2a65-4d4d-9245-bb773e4977d3"
    consultation_id = "240cda52-947c-494e-ad80-ddb7e4873a86"
    timestamp = "2026-11-30T09:00:00Z"
    persisted: dict[str, str] = {}
    caregiver_changes: list[dict[str, object]] = []
    online = True

    async def store(key: str, value: str) -> None:
        persisted[key] = value

    async def read(key: str) -> str | None:
        return persisted.get(key)

    async def remove(key: str) -> None:
        persisted.pop(key, None)

    secure = Mock(get=AsyncMock(side_effect=read), set=AsyncMock(side_effect=store),
                  remove=AsyncMock(side_effect=remove))

    def backend(request: httpx.Request) -> httpx.Response:
        if not online:
            raise httpx.ConnectError("Offline", request=request)
        path = request.url.path
        if path == "/api/v1/auth/sign-in":
            return httpx.Response(200, json={
                "user_id": user_id, "access_token": "test-access", "refresh_token": "test-refresh",
            })
        if path == "/api/v1/auth/refresh":
            assert json.loads(request.content) == {"refresh_token": "test-refresh"}
            return httpx.Response(200, json={
                "user_id": user_id, "access_token": "new-access", "refresh_token": "new-refresh",
            })
        if path == "/api/v1/patients/me":
            assert request.headers["authorization"] in ("Bearer test-access", "Bearer new-access")
            return httpx.Response(200, json={
                "id": patient_id, "owner_user_id": user_id, "display_name": "Synthetic profile",
                "preferred_language": "en", "timezone": "Asia/Kolkata", "created_at": timestamp,
            })
        assert request.headers["authorization"] == "Bearer new-access"
        if path == f"/api/v1/patients/{patient_id}/caregiver":
            return httpx.Response(404)
        if path == "/api/v1/caregivers":
            payload = json.loads(request.content)
            caregiver_changes.append(payload)
            return httpx.Response(201, json={**payload, "id": "synthetic-caregiver", "created_at": timestamp})
        if path == f"/api/v1/patients/{patient_id}/transcripts":
            return httpx.Response(200, json={
                "items": [{"consultation_id": consultation_id, "recorded_at": timestamp}],
                "next_offset": None,
            })
        assert path == f"/api/v1/consultations/{consultation_id}/transcript"
        return httpx.Response(200, json={
            "consultation_id": consultation_id, "patient_id": patient_id,
            "transcription_status": "SUCCEEDED", "transcript_text": "Saved synthetic transcript",
            "updated_at": timestamp,
        })

    def api_factory(base_url: str, timeout_seconds: float) -> CaresaarApiClient:
        return CaresaarApiClient(base_url, timeout_seconds=timeout_seconds, transport=httpx.MockTransport(backend))

    monkeypatch.setenv("CARESAAR_API_BASE_URL", "https://phone.example.test")
    monkeypatch.setenv("FLET_APP_STORAGE_DATA", str(tmp_path))
    monkeypatch.setattr(home, "SecureStorage", lambda: secure)
    monkeypatch.setattr(home, "CaresaarApiClient", api_factory)
    alarms = Mock(spec=AndroidAlarmService)
    alarms.take_notification_tap.return_value = None
    monkeypatch.setattr(home, "AndroidAlarmService", lambda **_: alarms)

    def visible_controls(root: ft.Control) -> Iterator[ft.Control]:
        if not root.visible:
            return
        yield root
        if isinstance(root, (ft.Column, ft.Row)):
            for child in root.controls:
                yield from visible_controls(child)
        elif isinstance(root, (ft.SafeArea, ft.Container, ft.Semantics)) and root.content is not None:
            yield from visible_controls(root.content)

    async def tap(root: ft.Control, label: str) -> None:
        [button] = [item for item in visible_controls(root)
                    if isinstance(item, (ft.FilledButton, ft.OutlinedButton)) and item.content == label]
        assert button.on_click is not None and not button.disabled
        if signature(button.on_click).parameters:
            await button.on_click(ft.Event(control=button, name="click"))
        else:
            await button.on_click()

    async def run() -> None:
        nonlocal online
        first_page = Mock(spec=ft.Page)
        await home.show_home(first_page)
        first_page.add.assert_called_once()
        first = first_page.add.call_args.args[0]
        await tap(first, "हिन्दी")
        assert first_page.locale_configuration.current_locale.language_code == "hi"
        await tap(first, "English")
        await tap(first, "Sign in")
        email, password = [item for item in visible_controls(first) if isinstance(item, ft.TextField)]
        email.value = "test@example.test"
        password.value = "synthetic-password"
        await tap(first, "Sign in")
        assert [json.loads(value)["refresh_token"] for value in persisted.values()] == ["test-refresh"]

        new_page = Mock(spec=ft.Page)
        new_page.platform = ft.PagePlatform.ANDROID
        new_page.web = False
        online = False
        await home.show_home(new_page)
        new_page.add.assert_called_once()
        reopened = new_page.add.call_args.args[0]
        await tap(reopened, "Medicine Reminder")
        assert any(isinstance(item, ft.Text) and item.value == "No upcoming reminders from your approved schedules."
                   for item in visible_controls(reopened))
        await tap(reopened, "Back")
        online = True
        await tap(reopened, "Restore sign-in")
        assert [json.loads(value)["refresh_token"] for value in persisted.values()] == ["new-refresh"]
        await tap(reopened, "Caregiver settings")
        name, phone = [item for item in visible_controls(reopened) if isinstance(item, ft.TextField)]
        [opt_in] = [item for item in visible_controls(reopened) if isinstance(item, ft.Checkbox)]
        name.value, phone.value = "Synthetic caregiver", "+910000000001"
        assert not opt_in.value
        await tap(reopened, "Save caregiver")
        assert caregiver_changes[-1]["whatsapp_opt_in_at"] is None
        opt_in.value = True
        assert opt_in.on_change is not None
        await opt_in.on_change()
        await tap(reopened, "Save caregiver")
        assert caregiver_changes[-1]["whatsapp_opt_in_at"] is not None
        phone.value = "+910000000002"
        assert phone.on_change is not None
        await phone.on_change()
        assert not opt_in.value
        await tap(reopened, "Save caregiver")
        assert caregiver_changes[-1]["phone_e164"] == "+910000000002"
        assert caregiver_changes[-1]["whatsapp_opt_in_at"] is None
        await tap(reopened, "Back")
        await tap(reopened, "Saved transcripts")
        await tap(reopened, "30/11/2026, 14:30:00")
        [text] = [item for item in visible_controls(reopened) if isinstance(item, ft.TextField)]
        assert text.value == "Saved synthetic transcript"
        await tap(reopened, "Review Medicines")
        assert any(
            isinstance(item, ft.FilledButton) and item.content == "Find medicines in transcript"
            for item in visible_controls(reopened)
        )
        await tap(reopened, "Back")
        await tap(reopened, "Done")
        await tap(reopened, "Back")
        await tap(reopened, "Sign out")
        assert not persisted

    asyncio.run(run())


def test_android_alarm_handoff_reads_only_approved_occurrences(tmp_path: Path) -> None:
    async def run() -> None:
        path = tmp_path / "caresaar_local.db"
        patient = PatientProfile("synthetic-patient", "Synthetic profile", timezone="UTC")
        with closing(LocalDatabase(path)) as db:
            db.upsert_patient(patient)

        native = Mock(spec=AndroidAlarmService)
        page = Mock(spec=ft.Page)
        view = AndroidPatientReminders(page, native, path, patient, "en", Mock())
        assert await view.schedule() == []
        native.reconcile.assert_not_called()

        due = datetime.now(UTC) + timedelta(minutes=10)
        with closing(LocalDatabase(path)) as db:
            db.save_confirmed_medication_and_schedule(
                ConfirmedMedication("synthetic-medicine", patient.id, "synthetic-rx", "Practice medicine"),
                MedicationSchedule(
                    "synthetic-schedule", "synthetic-medicine", patient.id, "daily",
                    (due.strftime("%H:%M"),), start_date=due.date(), end_date=due.date(), timezone="UTC",
                ),
            )
        first = await view.schedule()
        assert len(first) == 1
        native.reconcile.assert_awaited_once()
        assert native.reconcile.call_args.args[0] == first[0]
        assert native.reconcile.call_args.args[1] == path
        assert [item.id for item in await view.schedule()] == [first[0].id]

    asyncio.run(run())
