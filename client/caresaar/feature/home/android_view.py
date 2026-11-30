"""Accessible Android home and patient setup screens."""

from __future__ import annotations

import asyncio
import os
import sqlite3
from pathlib import Path

import flet as ft

from caresaar.core.error.errors import ClientError, ErrorKind
from caresaar.core.network.api_client import CaresaarApiClient
from caresaar.core.ui.strings import get_strings
from caresaar.core.ui.theme import DEFAULT_THEME
from caresaar.feature.home.presenter import HomeSummary
from caresaar.feature.onboarding.presenter import PatientSetupPresenter, load_backend_origin


async def show_home(page: ft.Page) -> None:
    theme = DEFAULT_THEME
    page.theme_mode = ft.ThemeMode.LIGHT
    page.theme = ft.Theme(color_scheme_seed=theme.accent)
    page.bgcolor = theme.bg_primary
    page.padding = 0

    origin = load_backend_origin()
    directory = os.getenv("FLET_APP_STORAGE_DATA")
    setup = (
        PatientSetupPresenter(CaresaarApiClient(origin, timeout_seconds=15), Path(directory))
        if origin and directory
        else None
    )
    alert_status: str | None = None
    language = "en"
    summary: HomeSummary | None = None
    setting_up = False
    creating_account = False
    busy = False
    feedback: str | None = None
    notice: str | None = None
    content = ft.Column(
        spacing=20,
        scroll=ft.ScrollMode.AUTO,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )
    email = ft.TextField(keyboard_type=ft.KeyboardType.EMAIL, max_length=254)
    password = ft.TextField(password=True, can_reveal_password=True, max_length=256)
    confirm_password = ft.TextField(password=True, can_reveal_password=True, max_length=256)
    name = ft.TextField(max_length=120, capitalization=ft.TextCapitalization.WORDS)

    def render() -> None:
        strings = get_strings(language)
        title = strings["app_title"]
        page.title = title
        content.controls = [
            ft.Text(title, size=28, weight=ft.FontWeight.BOLD, color=theme.fg_primary),
            ft.OutlinedButton(
                "हिन्दी" if language == "en" else "English",
                height=theme.button_min_height_px,
                disabled=busy,
                on_click=change_language,
            ),
        ]
        signed_in = bool(setup and setup.signed_in)
        if setting_up:
            if setup is None:
                message = "local_data_unavailable" if origin else "sign_in_unavailable"
                content.controls.append(ft.Text(strings[message], size=18, color=theme.error_fg))
            else:
                account_action = "create_account" if creating_account else "sign_in"
                heading = "set_up_profile" if signed_in else account_action
                content.controls.append(ft.Text(strings[heading], size=22, weight=ft.FontWeight.BOLD))
                email.label = strings["email_label"]
                password.label = strings["password_label"]
                confirm_password.label = strings["confirm_password"]
                name.label = strings["patient_name_label"]
                for field in (email, password, confirm_password, name):
                    field.disabled = busy
                content.controls.extend([name] if signed_in else [email, password])
                if creating_account and not signed_in:
                    content.controls.append(confirm_password)
                submit_label = "save_profile" if signed_in else account_action
                content.controls.append(
                    ft.FilledButton(
                        strings["working"] if busy else strings[submit_label],
                        height=theme.button_min_height_px,
                        disabled=busy,
                        on_click=submit,
                    )
                )
                if not signed_in:
                    switch_label = "back_to_sign_in" if creating_account else "create_account"
                    content.controls.append(
                        ft.OutlinedButton(
                            strings[switch_label],
                            height=theme.button_min_height_px,
                            disabled=busy,
                            on_click=switch_account_mode,
                        )
                    )
            if notice:
                content.controls.append(
                    ft.Semantics(content=ft.Text(strings[notice], size=18), live_region=True)
                )
            if feedback:
                content.controls.append(
                    ft.Semantics(
                        content=ft.Text(strings[feedback], size=18, color=theme.error_fg),
                        live_region=True,
                    )
                )
        else:
            profile = summary.patient if summary else None
            details: list[ft.Control] = [
                ft.Text(strings["nav_home"], size=22, weight=ft.FontWeight.BOLD),
                ft.Text(profile.display_name if profile else strings["no_local_profile"], size=18),
            ]
            if summary is not None:
                schedule_count = summary.active_schedule_count
                details.append(
                    ft.Text(
                        strings["local_schedule_count"].format(count=schedule_count)
                        if schedule_count
                        else strings["no_approved_schedules"],
                        size=18,
                        color=theme.fg_muted,
                    )
                )
            if signed_in and profile:
                details.append(ft.OutlinedButton(
                    "Sync caregiver alerts" if language == "en" else "देखभालकर्ता अलर्ट जाँचें",
                    on_click=sync_alerts, disabled=busy, height=theme.button_min_height_px,
                ))
                if alert_status:
                    details.append(ft.Text(alert_status, size=20))
            content.controls.append(
                ft.Container(
                    content=ft.Column(controls=details, spacing=12),
                    padding=20,
                    bgcolor=theme.bg_card,
                    border_radius=16,
                )
            )
            if not signed_in:
                content.controls.append(
                    ft.FilledButton(
                        strings["set_up_profile"],
                        height=theme.button_min_height_px,
                        on_click=open_setup,
                    )
                )
        if signed_in or setting_up:
            content.controls.append(
                ft.OutlinedButton(
                    strings["sign_out" if signed_in else "back"],
                    height=theme.button_min_height_px,
                    disabled=busy,
                    on_click=back_or_sign_out,
                )
            )
        page.update()

    async def sync_alerts() -> None:
        nonlocal busy, alert_status
        if busy or not setup or not setup.signed_in:
            return
        busy = True
        render()
        try:
            alert_status = await asyncio.to_thread(setup.sync_caregiver_alerts)
        except (ClientError, ValueError, OSError, sqlite3.Error):
            alert_status = "Caregiver status unavailable. Check the connection and sign-in."
        finally:
            busy = False
            render()

    async def change_language() -> None:
        nonlocal language
        if not busy:
            language = "hi" if language == "en" else "en"
            render()

    async def open_setup() -> None:
        nonlocal setting_up
        setting_up = True
        render()

    async def switch_account_mode() -> None:
        nonlocal creating_account, feedback, notice
        if busy:
            return
        creating_account = not creating_account
        password.value = ""
        confirm_password.value = ""
        feedback = None
        notice = None
        render()

    async def submit() -> None:
        nonlocal busy, creating_account, feedback, language, notice, setting_up, summary
        if busy or setup is None:
            return
        authenticating = not setup.signed_in
        signing_up = authenticating and creating_account
        email_value = (email.value or "").strip()
        password_value = password.value or ""
        name_value = (name.value or "").strip()
        if authenticating and ("@" not in email_value or not password_value):
            feedback = "enter_sign_in_details"
            render()
            return
        if signing_up and password_value != (confirm_password.value or ""):
            feedback = "passwords_do_not_match"
            render()
            return
        if not authenticating and not name_value:
            feedback = "enter_patient_name"
            render()
            return

        password.value = ""
        confirm_password.value = ""
        busy = True
        feedback = None
        notice = None
        render()
        try:
            if signing_up:
                summary = await asyncio.to_thread(setup.sign_up, email_value, password_value)
                creating_account = False
                if not setup.signed_in:
                    notice = "confirm_account_email"
            elif authenticating:
                summary = await asyncio.to_thread(setup.sign_in, email_value, password_value)
            else:
                summary = await asyncio.to_thread(setup.set_up_profile, name_value, language)
            if summary is not None and summary.patient is not None:
                language = summary.patient.preferred_language
                setting_up = False
        except ClientError as exc:
            feedback = "sign_up_failed" if signing_up else "profile_request_failed"
            if exc.kind == ErrorKind.NETWORK_UNAVAILABLE:
                feedback = "profile_network_unavailable"
            elif exc.kind == ErrorKind.UNAUTHORIZED:
                if not signing_up:
                    feedback = "sign_in_rejected" if authenticating else "sign_in_again"
                setup.sign_out()
                summary = None
        finally:
            busy = False
            render()

    async def back_or_sign_out() -> None:
        nonlocal setting_up, creating_account, feedback, notice, summary, alert_status
        if busy:
            return
        if setup is not None:
            setup.sign_out()
        email.value = ""
        password.value = ""
        confirm_password.value = ""
        name.value = ""
        setting_up = False
        creating_account = False
        feedback = None
        notice = None
        summary = None
        alert_status = None
        render()

    page.add(ft.SafeArea(content, expand=True, minimum_padding=24))
    render()
