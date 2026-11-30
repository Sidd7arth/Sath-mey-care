"""Read-only medicine lookup results for Android prescription review."""

from urllib.parse import urlsplit

import flet as ft

from caresaar.core.ui.android import THEME, body, heading, panel
from caresaar.feature.medicines.presenter import MedicineEnrichmentState


def medicine_details(result: MedicineEnrichmentState, strings: dict[str, str]) -> ft.Column:
    def placeholder() -> ft.Control:
        return ft.Container(
            content=body(strings["no_image"], muted=True),
            padding=12,
            border_radius=8,
            bgcolor=THEME.bg_primary,
        )

    provider_status = result.provider_status
    if provider_status == "ok" and not result.candidates:
        provider_status = "no_match"
    status = strings.get(f"lookup_{provider_status}", strings["lookup_unavailable"])
    controls: list[ft.Control] = [body(status)]
    if result.is_demo and provider_status != "demo_mode":
        controls.append(body(strings["lookup_demo"]))
    if not result.candidates:
        controls.append(placeholder())
    for item in result.candidates:
        attributes = " · ".join(value for value in (item.name, item.strength, item.formulation) if value)
        match = strings.get(f"match_{item.match_status}", strings["match_UNAVAILABLE"])
        source = strings["medicine_source"].format(source=item.source)
        image = placeholder()
        if (
            not result.is_demo
            and item.match_status == "VERIFIED_TEXT_MATCH"
            and item.image_url
            and _is_https_image(item.image_url)
        ):
            image = ft.Image(
                src=item.image_url,
                height=140,
                fit=ft.BoxFit.CONTAIN,
                semantics_label=strings["medicine_image"],
                error_content=placeholder(),
            )
        controls.append(panel([heading(attributes, level=3), body(match), body(source, muted=True), image]))
    return ft.Column(controls=controls, spacing=12)


def _is_https_image(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        return parsed.scheme == "https" and bool(parsed.hostname) and parsed.username is None
    except ValueError:
        return False
