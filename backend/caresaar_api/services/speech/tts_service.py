"""Neutral reminder announcement builder and TTS synthesis service."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from caresaar_api.services.speech.google_tts_adapter import (
    TextToSpeechProvider,
    TtsAsset,
    TtsInput,
)

_FOOD_EN: dict[str, str] = {
    "after_food": "after food",
    "before_food": "before food",
    "with_food": "with food",
}

_FOOD_HI: dict[str, str] = {
    "after_food": "खाना खाने के बाद",
    "before_food": "खाना खाने से पहले",
    "with_food": "खाने के साथ",
}


def build_neutral_announcement(
    *,
    patient_name: str,
    medicine_name: str,
    strength: str | None,
    formulation: str | None,
    food_instruction: str | None,
    local_time: str,
    language: str,
    dose_instruction: str | None = None,
) -> str:
    """Construct neutral reminder text strictly from confirmed schedule attributes."""
    details = " ".join(part for part in (medicine_name, strength, formulation) if part).strip()
    if language.startswith("hi"):
        food_hi = _FOOD_HI.get(food_instruction or "", "")
        food_clause = f" {food_hi}" if food_hi else ""
        if dose_instruction:
            return f"{patient_name} जी, {local_time}। {details}। {dose_instruction}{food_clause}"
        return (
            f"{patient_name} जी, {local_time} का समय हो गया है। "
            f"कृपया {details}{food_clause} लें।"
        )
    food_en = _FOOD_EN.get(food_instruction or "", "")
    food_clause = f" {food_en}" if food_en else ""
    if dose_instruction:
        return f"Reminder for {patient_name} at {local_time}. {details}. {dose_instruction} {food_en}".strip()
    return f"Reminder for {patient_name}. It is {local_time}. Please take {details}{food_clause}."


def compute_phrase_hash(text: str, language_code: str, schedule_version: int) -> str:
    raw = f"v{schedule_version}:{language_code}:{text}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]


@dataclass(frozen=True)
class SynthesizedScheduleAudio:
    phrase_hash: str
    announcement_text: str
    asset: TtsAsset


class TtsService:
    """Coordinates neutral announcement wording and Google TTS synthesis."""

    def __init__(self, provider: TextToSpeechProvider) -> None:
        self._provider = provider

    async def synthesize_for_schedule(
        self,
        *,
        patient_name: str,
        medicine_name: str,
        strength: str | None,
        formulation: str | None,
        food_instruction: str | None,
        local_time: str,
        language: str,
        schedule_version: int,
        dose_instruction: str | None = None,
    ) -> SynthesizedScheduleAudio:
        lang_code = "hi-IN" if language.startswith("hi") else "en-IN"
        text = build_neutral_announcement(
            patient_name=patient_name,
            medicine_name=medicine_name,
            strength=strength,
            formulation=formulation,
            food_instruction=food_instruction,
            local_time=local_time,
            language=lang_code,
            dose_instruction=dose_instruction,
        )
        phrase_hash = compute_phrase_hash(text, lang_code, schedule_version)
        asset = await self._provider.synthesize(TtsInput(text=text, language_code=lang_code))
        return SynthesizedScheduleAudio(
            phrase_hash=phrase_hash,
            announcement_text=text,
            asset=asset,
        )
