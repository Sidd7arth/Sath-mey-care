"""Signed-in Android settings for one primary caregiver and recorded consent."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import flet as ft

from caresaar.core.error.errors import ClientError, ErrorKind
from caresaar.core.network.api_client import CaresaarApiClient, RemoteCaregiver
from caresaar.core.ui.android import body, button, heading, panel, status
from caresaar.core.ui.strings import get_strings
from caresaar.feature.caregiver.presenter import save_online_caregiver


class AndroidCaregiverSettings:
    def __init__(
        self,
        page: ft.Page,
        api: CaresaarApiClient,
        patient_id: str,
        language: str,
        on_back: Callable[[], Awaitable[None]],
    ) -> None:
        self._page = page
        self._api = api
        self._patient_id = patient_id
        self._on_back = on_back
        self._strings = get_strings(language)
        self._saved: RemoteCaregiver | None = None
        self._loaded = False
        self._busy = True
        self._message = "working"
        self._error = False
        self._consented_phone = ""
        self._name = ft.TextField(label=self._strings["caregiver_name_label"], max_length=120)
        self._phone = ft.TextField(
            label=self._strings["caregiver_phone_label"],
            keyboard_type=ft.KeyboardType.PHONE,
            max_length=16,
            on_change=self._phone_changed,
        )
        self._opt_in = ft.Checkbox(
            label=self._strings["caregiver_opt_in"], on_change=self._consent_changed
        )
        self.control = ft.Column(spacing=16, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self._render()

    async def _consent_changed(self) -> None:
        self._consented_phone = (self._phone.value or "").strip() if self._opt_in.value else ""

    async def _phone_changed(self) -> None:
        if self._opt_in.value and (self._phone.value or "").strip() != self._consented_phone:
            self._opt_in.value = False
            self._consented_phone = ""
            self._page.update()

    def _render(self) -> None:
        strings = self._strings
        controls: list[ft.Control] = [
            heading(strings["nav_caregiver"]),
            body(strings["caregiver_explanation"]),
        ]
        if self._loaded:
            for field in (self._name, self._phone, self._opt_in):
                field.disabled = self._busy
            controls.append(
                panel(
                    [
                        self._name,
                        self._phone,
                        self._opt_in,
                        button(
                            strings["save_caregiver"], self._save, primary=True, disabled=self._busy
                        ),
                    ]
                )
            )
        if self._message:
            controls.append(status(strings[self._message], error=self._error))
        if not self._busy and not self._loaded:
            controls.append(button(strings["caregiver_retry"], self.load))
        controls.append(button(strings["back"], self._on_back, disabled=self._busy))
        self.control.controls = controls

    def _update(self) -> None:
        self._render()
        self._page.update()

    async def load(self) -> None:
        self._busy, self._message, self._error = True, "working", False
        self._update()
        try:
            self._saved = await asyncio.to_thread(self._api.get_primary_caregiver, self._patient_id)
            if self._saved:
                self._name.value = self._saved.display_name
                self._phone.value = self._saved.phone_e164
                self._opt_in.value = self._saved.whatsapp_opt_in_at is not None
                await self._consent_changed()
            self._loaded, self._message = True, ""
        except ClientError:
            self._message, self._error = "caregiver_load_failed", True
        finally:
            self._busy = False
            self._update()

    async def _save(self) -> None:
        if self._busy or not self._loaded:
            return
        phone = (self._phone.value or "").strip()
        opted_in = bool(self._opt_in.value and phone == self._consented_phone)
        self._busy, self._message, self._error = True, "working", False
        self._update()
        try:
            self._saved = await asyncio.to_thread(
                save_online_caregiver,
                self._api,
                self._patient_id,
                self._name.value or "",
                phone,
                opted_in,
                self._saved,
            )
            self._opt_in.value = self._saved.whatsapp_opt_in_at is not None
            await self._consent_changed()
            self._message = (
                "caregiver_saved" if self._opt_in.value else "caregiver_saved_without_alerts"
            )
        except ClientError as exc:
            self._error = True
            self._message = (
                "caregiver_invalid" if exc.kind == ErrorKind.VALIDATION else "caregiver_save_failed"
            )
        finally:
            self._busy = False
            self._update()
