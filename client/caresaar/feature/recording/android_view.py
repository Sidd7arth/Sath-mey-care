"""Android consultation capture and transcript review screen."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from time import monotonic

import flet as ft

from caresaar.audio.recording.android_recorder import AndroidWavRecorder
from caresaar.audio.upload.uploader import (
    ConsultationUploadCoordinator,
    LocalAudioValidation,
    UploadStatus,
)
from caresaar.core.error.errors import ClientError, ErrorKind
from caresaar.core.network.api_client import CaresaarApiClient, RemoteTranscript
from caresaar.core.permissions.permissions import PermissionKind, explain_permission_requirement
from caresaar.core.ui.strings import get_strings
from caresaar.core.ui.theme import DEFAULT_THEME
from caresaar.feature.transcript.presenter import TranscriptPresenter, TranscriptUiStatus

RECORDING_LIMIT_SECONDS = 55


class AndroidConsultationView:
    def __init__(
        self,
        page: ft.Page,
        api: CaresaarApiClient,
        recorder: AndroidWavRecorder,
        patient_id: str,
        language: str,
        on_back: Callable[[], None],
        on_session_expired: Callable[[], Awaitable[None]],
        on_transcript_reviewed: Callable[[str], Awaitable[None]] | None = None,
        saved_transcript: RemoteTranscript | None = None,
    ) -> None:
        self._page = page
        self._api = api
        self._recorder = recorder
        self._patient_id = patient_id
        self._language = language
        self._strings = get_strings(language)
        self._language_hint = "hi-IN" if language == "hi" else "en-IN"
        self._on_back = on_back
        self._on_session_expired = on_session_expired
        self._on_transcript_reviewed = on_transcript_reviewed
        self._upload = ConsultationUploadCoordinator(api)
        self._transcript = TranscriptPresenter(api)
        self._audio: LocalAudioValidation | None = None
        self._consultation_id: str | None = None
        self._started_at: float | None = None
        self._timer: asyncio.Task[None] | None = None
        self._foreground = True
        self._starting_capture = False
        self._interrupted = False
        self._busy = False
        self._show_transcript = False
        self._manually_entered = False
        self._transcript_saved = False
        self._error_key: str | None = None
        self._consent = ft.Checkbox(
            label=self._strings["confirm_recording_consent"], on_change=self._update
        )
        self._text = ft.TextField(
            label=self._strings["nav_transcript"], multiline=True, min_lines=5, max_lines=14,
            text_size=18, max_length=50000, on_change=self._transcript_changed,
        )
        if saved_transcript is not None:
            state = self._transcript.apply_remote_transcript(saved_transcript)
            self._consultation_id = saved_transcript.consultation_id
            self._text.value = state.transcript_text
            self._show_transcript = True
            self._transcript_saved = True
        self.control = ft.Column(spacing=16, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self._render()

    def _button(
        self, key: str, handler: Callable[[ft.Event], Awaitable[None]], *, disabled: bool = False
    ) -> ft.FilledButton:
        return ft.FilledButton(
            self._strings[key],
            on_click=handler,
            height=DEFAULT_THEME.button_min_height_px,
            disabled=self._busy or disabled,
        )

    def _render(self) -> None:
        title = "nav_transcript" if self._show_transcript else "nav_recording"
        controls: list[ft.Control] = [
            ft.Text(self._strings[title], size=24, weight=ft.FontWeight.BOLD),
        ]
        if self._show_transcript:
            self._text.disabled = self._busy
            if self._manually_entered:
                controls.append(ft.Text(self._strings["manual_transcript_notice"], size=18))
            controls.extend([self._text, self._button("save_transcript", self._save)])
            if self._transcript_saved:
                controls.append(ft.Text(self._strings["transcript_saved"], size=18))
                if self._on_transcript_reviewed is not None:
                    controls.append(self._button("nav_prescription_review", self._continue_to_review))
        elif self._started_at is not None:
            seconds = min(RECORDING_LIMIT_SECONDS, int(monotonic() - self._started_at))
            controls.extend([
                ft.Text(self._strings["recording_elapsed"].format(seconds=seconds), size=22),
                self._button("stop_recording", self._stop),
                self._button("discard_recording", self._discard),
            ])
        elif self._audio is not None:
            duration = round(self._audio.duration_seconds or 0, 1)
            controls.extend([
                ft.Text(self._strings["recording_ready"].format(seconds=duration), size=18),
                self._button(
                    "retry_transcription" if self._error_key else "submit_recording", self._submit
                ),
                self._button("discard_recording", self._discard),
            ])
            if self._error_key:
                controls.append(self._button("manual_transcript", self._enter_manually))
        else:
            self._consent.disabled = self._busy
            controls.extend([
                ft.Text(self._strings["consent_banner"], size=18),
                ft.Text(self._strings["recording_limit"].format(seconds=RECORDING_LIMIT_SECONDS), size=16),
                self._consent,
                self._button("start_recording", self._start, disabled=not self._consent.value),
                self._button("manual_transcript", self._enter_manually),
            ])
        if self._busy:
            controls.append(ft.Semantics(content=ft.Text(self._strings["working"]), live_region=True))
        if self._error_key:
            error = (
                explain_permission_requirement(PermissionKind.MICROPHONE, self._language)
                if self._error_key == "microphone_permission" else self._strings[self._error_key]
            )
            controls.append(ft.Semantics(
                content=ft.Text(error, size=18, color=DEFAULT_THEME.error_fg), live_region=True
            ))
            if self._error_key == "recording_cleanup_failed":
                controls.append(self._button("discard_recording", self._discard))
        controls.append(ft.OutlinedButton(
            self._strings["done" if self._transcript_saved else "back"], on_click=self._back, disabled=self._busy,
            height=DEFAULT_THEME.button_min_height_px,
        ))
        self.control.controls = controls

    def _update(self, _event: ft.Event | None = None) -> None:
        self._render()
        self._page.update()

    def _transcript_changed(self, _event: ft.Event) -> None:
        if self._transcript_saved:
            self._transcript_saved = False
            self._update()

    async def _start(self, _event: ft.Event) -> None:
        if self._busy or not self._foreground or not self._consent.value:
            return
        self._busy = True
        self._error_key = None
        self._interrupted = False
        self._update()
        try:
            if not await self._recorder.request_permission():
                self._error_key = "microphone_permission"
            elif self._foreground:
                self._starting_capture = True
                await self._recorder.start()
                if self._interrupted:
                    if await self._clear_recording():
                        self._error_key = "recording_interrupted"
                else:
                    self._started_at = monotonic()
                    self._timer = asyncio.create_task(self._count_recording_time())
        except (ClientError, OSError, RuntimeError, TimeoutError, ValueError):
            if await self._clear_recording():
                self._error_key = "recording_failed"
        finally:
            self._starting_capture = False
            self._busy = False
            self._update()

    async def _count_recording_time(self) -> None:
        while self._started_at is not None:
            await asyncio.sleep(1)
            if self._started_at is None:
                return
            if monotonic() - self._started_at >= RECORDING_LIMIT_SECONDS:
                await self._stop()
                return
            self._update()

    def _stop_timer(self) -> None:
        if self._timer is not None and self._timer is not asyncio.current_task():
            self._timer.cancel()
        self._timer = None

    async def _stop(self, _event: ft.Event | None = None) -> None:
        if self._busy or self._started_at is None:
            return
        self._busy = True
        self._stop_timer()
        self._update()
        try:
            self._audio = await self._recorder.stop()
            if self._interrupted and await self._clear_recording():
                self._error_key = "recording_interrupted"
        except (ClientError, OSError, RuntimeError, TimeoutError, ValueError):
            if await self._clear_recording():
                self._error_key = "recording_failed"
        finally:
            self._started_at = None
            self._busy = False
            self._update()

    async def _clear_recording(self) -> bool:
        self._stop_timer()
        self._started_at = None
        self._audio = None
        try:
            await self._recorder.discard()
        except (OSError, RuntimeError, TimeoutError, ValueError):
            self._error_key = "recording_cleanup_failed"
            return False
        return True

    async def _discard(self, _event: ft.Event | None = None) -> None:
        if self._busy:
            return
        self._busy = True
        self._error_key = None
        try:
            await self._clear_recording()
            self._upload.reset()
            self._consent.value = False
        finally:
            self._busy = False
            self._update()

    async def on_lifecycle(self, event: ft.AppLifecycleStateChangeEvent) -> None:
        if (
            event.state == ft.AppLifecycleState.INACTIVE
            and self._started_at is None
            and not self._starting_capture
        ):
            # Android can emit INACTIVE while its microphone permission dialog is visible.
            return
        self._foreground = event.state in (ft.AppLifecycleState.RESUME, ft.AppLifecycleState.SHOW)
        if not self._foreground and (self._started_at is not None or self._starting_capture):
            self._interrupted = True
            if not self._busy:
                await self._discard()
                self._error_key = self._error_key or "recording_interrupted"
                self._update()

    async def _submit(self, _event: ft.Event) -> None:
        if self._busy or self._audio is None:
            return
        self._busy = True
        self._error_key = None
        self._update()
        try:
            existing_id = self._upload.consultation_id
            if self._upload.status == UploadStatus.UPLOADED and existing_id:
                remote = await asyncio.to_thread(self._api.transcribe_consultation, existing_id)
            else:
                _, remote = await asyncio.to_thread(
                    self._upload.upload_and_transcribe, self._patient_id,
                    self._audio.path, self._language_hint,
                )
            state = self._transcript.apply_remote_transcript(remote)
            self._consultation_id = remote.consultation_id
            if state.status == TranscriptUiStatus.SUCCEEDED:
                await self._clear_recording()
                self._text.value = state.transcript_text
                self._show_transcript = True
            else:
                self._error_key = (
                    "transcript_empty" if state.status == TranscriptUiStatus.EMPTY
                    else "transcription_failed"
                )
        except ClientError as exc:
            if exc.kind == ErrorKind.UNAUTHORIZED:
                await self._clear_recording()
                await self._on_session_expired()
                return
            self._error_key = (
                "transcription_unavailable" if exc.kind == ErrorKind.UNAVAILABLE
                else "transcription_failed"
            )
        finally:
            self._busy = False
            self._update()

    async def _enter_manually(self, _event: ft.Event) -> None:
        if self._busy:
            return
        self._busy = True
        self._error_key = None
        try:
            if await self._clear_recording():
                self._show_transcript = True
                self._manually_entered = True
                self._consultation_id = self._upload.consultation_id
        finally:
            self._busy = False
            self._update()

    async def _save(self, _event: ft.Event) -> None:
        if self._busy:
            return
        text = (self._text.value or "").strip()
        if not text:
            self._error_key = "transcript_required"
            self._update()
            return
        self._busy = True
        self._error_key = None
        self._update()
        try:
            if self._consultation_id is None:
                consultation = await asyncio.to_thread(
                    self._api.create_consultation, self._patient_id, self._language_hint
                )
                self._consultation_id = consultation.id
            if text != self._transcript.state.transcript_text:
                remote = await asyncio.to_thread(
                    self._api.update_transcript, self._consultation_id, text
                )
                self._transcript.apply_remote_transcript(remote)
            self._text.value = text
            self._transcript_saved = True
        except ClientError as exc:
            if exc.kind == ErrorKind.UNAUTHORIZED:
                await self._on_session_expired()
                return
            self._error_key = "transcript_save_failed"
        finally:
            self._busy = False
            self._update()

    async def _continue_to_review(self, _event: ft.Event) -> None:
        if self._transcript_saved and self._consultation_id and self._on_transcript_reviewed:
            await self._on_transcript_reviewed(self._consultation_id)

    async def _back(self, _event: ft.Event) -> None:
        if self._busy:
            return
        self._busy = True
        try:
            if await self._clear_recording():
                self._on_back()
                return
        finally:
            self._busy = False
        self._update()
