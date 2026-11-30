"""Browse an authenticated patient's saved transcripts on Android."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import flet as ft

from caresaar.core.error.errors import ClientError, ErrorKind
from caresaar.core.network.api_client import (
    CaresaarApiClient,
    RemoteTranscript,
    RemoteTranscriptSummary,
)
from caresaar.core.time.clock import ensure_iana_timezone
from caresaar.core.ui.strings import get_strings
from caresaar.core.ui.theme import DEFAULT_THEME
from caresaar.domain.model.models import PatientProfile


class AndroidTranscriptHistory:
    def __init__(
        self,
        page: ft.Page,
        api: CaresaarApiClient,
        patient: PatientProfile,
        language: str,
        on_open: Callable[[RemoteTranscript], None],
        on_back: Callable[[], None],
        on_session_expired: Callable[[], Awaitable[None]],
    ) -> None:
        self._page = page
        self._api = api
        self._patient_id = patient.id
        self._timezone = ensure_iana_timezone(patient.timezone)
        self._strings = get_strings(language)
        self._on_open = on_open
        self._on_back = on_back
        self._on_session_expired = on_session_expired
        self._entries: dict[str, RemoteTranscriptSummary] = {}
        self._next_offset: int | None = None
        self._busy = False
        self._loaded = False
        self._error = False
        self.control = ft.Column(spacing=16, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self._render()

    def _render(self) -> None:
        strings = self._strings
        height = DEFAULT_THEME.button_min_height_px
        controls: list[ft.Control] = [
            ft.Text(strings["saved_transcripts"], size=24, weight=ft.FontWeight.BOLD),
        ]
        for item in self._entries.values():
            recorded = item.recorded_at.astimezone(self._timezone).strftime("%d/%m/%Y, %H:%M:%S")
            controls.append(ft.OutlinedButton(
                recorded, height=height, disabled=self._busy, on_click=self._open,
                data=item.consultation_id,
            ))
        if self._busy:
            controls.append(ft.Semantics(content=ft.Text(strings["working"]), live_region=True))
        elif self._error:
            controls.append(ft.Text(strings["transcript_history_failed"], size=18))
            controls.append(ft.OutlinedButton(strings["retry"], height=height, on_click=self._retry))
        elif self._loaded and not self._entries:
            controls.append(ft.Text(strings["no_saved_transcripts"], size=18))
        if self._next_offset is not None:
            controls.append(ft.OutlinedButton(
                strings["older_transcripts"], height=height, disabled=self._busy,
                on_click=self._load_more,
            ))
        controls.append(ft.OutlinedButton(
            strings["back"], height=height, disabled=self._busy, on_click=self._back,
        ))
        self.control.controls = controls

    def _update(self) -> None:
        self._render()
        self._page.update()

    async def load(self, offset: int = 0) -> None:
        if self._busy:
            return
        self._busy = True
        self._error = False
        self._update()
        try:
            result = await asyncio.to_thread(self._api.list_transcripts, self._patient_id, offset)
            if offset == 0:
                self._entries.clear()
            self._entries.update((item.consultation_id, item) for item in result.items)
            self._next_offset = result.next_offset
            self._loaded = True
        except ClientError as exc:
            if exc.kind == ErrorKind.UNAUTHORIZED:
                await self._on_session_expired()
                return
            self._error = True
        finally:
            self._busy = False
            self._update()

    async def _open(self, event: ft.Event[ft.OutlinedButton]) -> None:
        if self._busy:
            return
        self._busy = True
        self._error = False
        self._update()
        try:
            transcript = await asyncio.to_thread(self._api.get_transcript, str(event.control.data))
            if transcript.patient_id == self._patient_id and transcript.transcript_text:
                self._on_open(transcript)
            else:
                self._error = True
        except ClientError as exc:
            if exc.kind == ErrorKind.UNAUTHORIZED:
                await self._on_session_expired()
                return
            self._error = True
        finally:
            self._busy = False
            self._update()

    async def _load_more(self, _event: ft.Event) -> None:
        if self._next_offset is not None:
            await self.load(self._next_offset)

    async def _retry(self, _event: ft.Event) -> None:
        await self.load()

    async def _back(self, _event: ft.Event) -> None:
        if not self._busy:
            self._on_back()
