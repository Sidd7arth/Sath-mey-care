"""Render the browser care routine with the Android client's Hindi and English labels."""

import json
from html import escape
from pathlib import Path
from string import Template
from typing import Annotated, Literal

from caresaar_api.config.settings import Settings, get_settings
from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse

from caresaar.core.ui.strings import get_strings

router = APIRouter()
_HOME = Template(Path(__file__).with_name("web_home.html").read_text(encoding="utf-8"))
_CLIP_LIMIT_SECONDS = 55
_BROWSER_LABELS = {
    "en": {
        "tab_privacy": "Your recording and notes stay in this tab. Refreshing or closing it clears them.",
        "mic_unavailable": "To record, open Caresaar in a browser with microphone access on localhost or HTTPS. You can also type your notes.",
        "mic_wait": "Waiting for microphone permission…",
        "cancel": "Cancel",
        "clip_ready": "Listen to your recording",
        "review_notes": "Review transcript",
        "edit_notes": "Edit transcript",
        "clear_notes": "Clear transcript",
        "notes_label": "Consultation notes",
        "reviewed_label": "Your transcript",
        "stt_missing": "Automatic transcription is unavailable. Google Speech credentials are not set.",
        "stt_android": "For Google transcription, record a consultation in the signed-in Android app.",
        "phone_schedules": "Open Caresaar on your Android phone to review medicines and approve reminder times.",
    },
    "hi": {
        "tab_privacy": "आपकी रिकॉर्डिंग और नोट्स इसी टैब में रहते हैं। टैब रीफ़्रेश या बंद करने पर ये मिट जाएँगे।",
        "mic_unavailable": "रिकॉर्ड करने के लिए माइक्रोफ़ोन की अनुमति वाले ब्राउज़र में localhost या HTTPS पर केयरसार खोलें। आप नोट्स भी लिख सकते हैं।",
        "mic_wait": "माइक्रोफ़ोन की अनुमति की प्रतीक्षा है…",
        "cancel": "रद्द करें",
        "clip_ready": "अपनी रिकॉर्डिंग सुनें",
        "review_notes": "ट्रांसक्रिप्ट देखें",
        "edit_notes": "ट्रांसक्रिप्ट में बदलाव करें",
        "clear_notes": "ट्रांसक्रिप्ट मिटाएँ",
        "notes_label": "परामर्श के नोट्स",
        "reviewed_label": "आपका ट्रांसक्रिप्ट",
        "stt_missing": "अपने आप ट्रांसक्रिप्ट बनाने की सुविधा उपलब्ध नहीं है। Google Speech के लिए ज़रूरी कुंजी सेट नहीं है।",
        "stt_android": "Google से ट्रांसक्रिप्ट बनाने के लिए Android ऐप में साइन इन करके परामर्श रिकॉर्ड करें।",
        "phone_schedules": "दवाएँ जाँचने और रिमाइंडर के समय की पुष्टि करने के लिए अपने Android फ़ोन पर केयरसार खोलें।",
    },
}


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
def home(
    settings: Annotated[Settings, Depends(get_settings)],
    lang: Literal["en", "hi"] = "en",
) -> HTMLResponse:
    speech_configured = settings.integration_readiness()["google_stt"] == "configured"
    catalogs = {}
    for language, labels in _BROWSER_LABELS.items():
        shared = get_strings(language)
        catalog = {key: shared[key] for key in (
            "app_title", "app_name", "care_routine", "nav_recording", "medicine_schedules",
            "start_recording", "stop_recording", "confirm_recording_consent", "discard_recording",
            "recording_limit", "recording_elapsed", "recording_interrupted", "recording_failed",
            "manual_transcript",
        )}
        catalog.update({k: v for k, v in labels.items() if not k.startswith("stt_")})
        catalog["speech_status"] = labels["stt_android" if speech_configured else "stt_missing"]
        catalog["recording_limit"] = catalog["recording_limit"].format(seconds=_CLIP_LIMIT_SECONDS)
        catalogs[language] = catalog
    html = _HOME.substitute(
        lang=lang,
        clip_limit=_CLIP_LIMIT_SECONDS,
        other_language="हिन्दी" if lang == "en" else "English",
        other_lang="hi" if lang == "en" else "en",
        catalogs=escape(json.dumps(catalogs, ensure_ascii=False), quote=True),
        **{key: escape(value) for key, value in catalogs[lang].items()},
    )
    return HTMLResponse(html, headers={
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": (
            "default-src 'none'; style-src 'self'; script-src 'self'; media-src blob:; "
            "base-uri 'none'; form-action 'none'"
        ),
        "Permissions-Policy": "microphone=(self), camera=()",
    })
