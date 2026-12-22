"""Tests for explicit foreground recording, upload validation, and transcript review."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import httpx
import pytest

from caresaar.audio.recording.recorder import ForegroundAudioRecorder, RecorderState
from caresaar.audio.upload.uploader import ConsultationUploadCoordinator, UploadStatus
from caresaar.core.error.errors import ClientError, ErrorKind
from caresaar.core.network.api_client import CaresaarApiClient
from caresaar.feature.recording.presenter import RecordingPresenter
from caresaar.feature.transcript.presenter import TranscriptPresenter, TranscriptUiStatus


class FakeCaptureSource:
    def __init__(self, fail_on_read: bool = False) -> None:
        self.started = False
        self.released = False
        self.fail_on_read = fail_on_read
        self._delivered = False

    def start(self, sample_rate_hz: int, channels: int) -> None:
        self.started = True
        self.released = False

    def read_pcm_frames(self) -> bytes:
        if self.fail_on_read:
            raise OSError("microphone disconnected")
        if self._delivered:
            return b""
        self._delivered = True
        return struct.pack("<" + "h" * 1600, *([100] * 1600))

    def stop_and_release(self) -> None:
        self.released = True


def test_foreground_consent_and_permission_guards(tmp_path: Path) -> None:
    capture = FakeCaptureSource()
    recorder = ForegroundAudioRecorder(tmp_path, capture_source=capture)

    # Background start must be blocked
    with pytest.raises(ClientError) as bg_exc:
        recorder.start_recording(
            foreground_active=False,
            mic_permission_granted=True,
            consent_confirmed=True,
        )
    assert bg_exc.value.kind == ErrorKind.PERMISSION_DENIED
    assert not capture.started

    # Denied microphone permission
    with pytest.raises(ClientError) as mic_exc:
        recorder.start_recording(
            foreground_active=True,
            mic_permission_granted=False,
            consent_confirmed=True,
        )
    assert recorder.state == RecorderState.PERMISSION_DENIED
    assert mic_exc.value.kind == ErrorKind.PERMISSION_DENIED

    # Missing consent confirmation
    with pytest.raises(ClientError) as consent_exc:
        recorder.start_recording(
            foreground_active=True,
            mic_permission_granted=True,
            consent_confirmed=False,
        )
    assert consent_exc.value.kind == ErrorKind.VALIDATION


def test_record_stop_releases_resources_and_discard_deletes_file(tmp_path: Path) -> None:
    capture = FakeCaptureSource()
    recorder = ForegroundAudioRecorder(tmp_path, capture_source=capture)

    recorder.start_recording(
        foreground_active=True,
        mic_permission_granted=True,
        consent_confirmed=True,
    )
    assert recorder.state == RecorderState.RECORDING
    recorder.capture_step()
    artifact = recorder.stop_recording()
    assert capture.released is True
    assert artifact.file_path.exists()
    assert artifact.duration_seconds > 0

    recorder.discard_recording()
    assert recorder.state == RecorderState.DISCARDED
    assert not artifact.file_path.exists()


def test_upload_retry_reuses_consultation_id_and_transcript_edits(tmp_path: Path) -> None:
    capture = FakeCaptureSource()
    recorder = ForegroundAudioRecorder(tmp_path, capture_source=capture)
    recorder.start_recording(
        foreground_active=True,
        mic_permission_granted=True,
        consent_confirmed=True,
    )
    recorder.capture_step()
    artifact = recorder.stop_recording()

    create_keys: list[str] = []
    upload_calls = 0
    transcribe_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal upload_calls, transcribe_calls
        if request.url.path == "/api/v1/consultations":
            create_keys.append(json.loads(request.content)["request_id"])
            if len(create_keys) == 1:
                raise httpx.ReadTimeout("Response lost", request=request)
            return httpx.Response(
                201,
                json={
                    "id": "consult-1",
                    "patient_id": "pat-1",
                    "language_hint": "hi-IN",
                    "transcription_status": "PENDING",
                    "has_audio": False,
                    "created_at": "2026-11-29T12:00:00Z",
                },
            )
        if request.url.path == "/api/v1/consultations/consult-1/audio":
            upload_calls += 1
            return httpx.Response(
                200,
                json={
                    "consultation_id": "consult-1",
                    "has_audio": True,
                    "size_bytes": artifact.size_bytes,
                    "encoding": "LINEAR16",
                    "duration_seconds": artifact.duration_seconds,
                    "retention_delete_at": "2026-11-30T12:00:00Z",
                },
            )
        if request.url.path == "/api/v1/consultations/consult-1/transcribe":
            transcribe_calls += 1
            if transcribe_calls == 1:
                return httpx.Response(
                    503,
                    json={"code": "http_503", "message": "STT temporarily busy", "diagnostic_id": "d1"},
                )
            return httpx.Response(
                200,
                json={
                    "consultation_id": "consult-1",
                    "patient_id": "pat-1",
                    "transcription_status": "SUCCEEDED",
                    "transcript_text": "Dolo 650 mg subah shaam",
                    "detected_language": "hi-IN",
                    "edited_by_user": False,
                    "updated_at": "2026-11-29T12:00:05Z",
                },
            )
        if request.url.path == "/api/v1/consultations/consult-1/transcript" and request.method == "PATCH":
            return httpx.Response(
                200,
                json={
                    "consultation_id": "consult-1",
                    "patient_id": "pat-1",
                    "transcription_status": "SUCCEEDED",
                    "transcript_text": "Dolo 650 mg tablet subah shaam",
                    "detected_language": "hi-IN",
                    "edited_by_user": True,
                    "updated_at": "2026-11-29T12:00:10Z",
                },
            )
        return httpx.Response(404)

    api = CaresaarApiClient(transport=httpx.MockTransport(handler))
    uploader = ConsultationUploadCoordinator(api)
    rec_presenter = RecordingPresenter(recorder, uploader)
    rec_presenter.state.artifact = artifact

    # Retry the lost create response with the same request ID.
    assert rec_presenter.submit_recording("pat-1", "hi-IN") is None
    assert uploader.status == UploadStatus.FAILED
    first = rec_presenter.submit_recording("pat-1", "hi-IN")
    assert first is None
    assert uploader.status == UploadStatus.UPLOADED
    assert uploader.consultation_id == "consult-1"

    # Transcription retries reuse the uploaded recording.
    second = rec_presenter.submit_recording("pat-1", "hi-IN")
    assert second is not None
    assert len(create_keys) == 2 and create_keys[0] == create_keys[1]
    assert upload_calls == 1

    tr_presenter = TranscriptPresenter(api)
    state = tr_presenter.apply_remote_transcript(second)
    assert state.status == TranscriptUiStatus.SUCCEEDED

    edited = tr_presenter.save_edited_transcript("consult-1", "Dolo 650 mg tablet subah shaam")
    assert edited.edited_by_user is True
    assert "tablet" in edited.transcript_text
