"""Shared Flet styles for the Android screens."""

from collections.abc import Awaitable, Callable

import flet as ft

from caresaar.core.ui.theme import AccessibleTheme

THEME = AccessibleTheme(
    bg_primary="#F7F7F2",
    bg_card="#FFFFFF",
    bg_sidebar="#EAF2EB",
    fg_primary="#182821",
    fg_muted="#40534A",
    accent="#215C43",
    accent_fg="#FFFFFF",
    warning_bg="#FFF3DA",
    warning_fg="#664414",
    error_bg="#FDEDEA",
    error_fg="#8D2A23",
    success_bg="#EAF2EB",
    success_fg="#215C43",
    font_size_title=32,
    font_size_heading=24,
    font_size_body=18,
    font_size_button=18,
    button_min_height_px=56,
)
OUTLINE = "#65776D"
CARD_BORDER = "#D6DED5"


def android_theme() -> ft.Theme:
    text_style = ft.TextStyle(size=THEME.font_size_body, color=THEME.fg_primary)
    return ft.Theme(
        color_scheme_seed=THEME.accent,
        color_scheme=ft.ColorScheme(
            primary=THEME.accent, on_primary=THEME.accent_fg,
            surface=THEME.bg_card, on_surface=THEME.fg_primary,
            on_surface_variant=THEME.fg_muted, outline=OUTLINE,
            error=THEME.error_fg, error_container=THEME.error_bg,
        ),
        input_decoration_theme=ft.InputDecorationTheme(
            border=ft.OutlineInputBorder(side=ft.BorderSide(1, OUTLINE), border_radius=10),
            label_style=text_style,
            floating_label_style=text_style,
            content_padding=ft.Padding.symmetric(horizontal=14, vertical=16),
        ),
        text_field_theme=ft.TextFieldTheme(text_style=text_style),
        dropdown_theme=ft.DropdownTheme(text_style=text_style),
        page_transitions=ft.PageTransitionsTheme(android=ft.PageTransitionTheme.NONE),
    )


def heading(value: str, *, level: int = 1) -> ft.Semantics:
    size = THEME.font_size_title if level == 1 else THEME.font_size_heading
    return ft.Semantics(
        header=True,
        heading_level=level,
        content=ft.Text(value, color=THEME.fg_primary, size=size, weight=ft.FontWeight.W_600),
    )


def body(value: str, *, muted: bool = False) -> ft.Text:
    color = THEME.fg_muted if muted else THEME.fg_primary
    return ft.Text(value, size=THEME.font_size_body, color=color)


def panel(controls: list[ft.Control]) -> ft.Container:
    return ft.Container(
        content=ft.Column(controls, spacing=16, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
        padding=18,
        bgcolor=THEME.bg_card,
        border=ft.Border.all(1, CARD_BORDER),
        border_radius=16,
    )


def status(value: str, *, error: bool = False) -> ft.Semantics:
    text = body(value)
    text.color = THEME.error_fg if error else THEME.fg_primary
    return ft.Semantics(
        live_region=True,
        content=ft.Container(
            content=text,
            bgcolor=THEME.error_bg if error else THEME.bg_sidebar,
            border_radius=10,
            padding=12,
        ),
    )


def button(
    label: str,
    action: Callable[[], Awaitable[None]],
    *,
    primary: bool = False,
    disabled: bool = False,
) -> ft.FilledButton | ft.OutlinedButton:
    control = ft.FilledButton if primary else ft.OutlinedButton
    return control(
        label,
        on_click=action,
        disabled=disabled,
        min_height=THEME.button_min_height_px,
        style=ft.ButtonStyle(
            text_style=ft.TextStyle(size=THEME.font_size_button, weight=ft.FontWeight.W_600),
            shape=ft.RoundedRectangleBorder(radius=10),
            padding=ft.Padding.symmetric(horizontal=16, vertical=12),
            animation_duration=0,
        ),
    )
