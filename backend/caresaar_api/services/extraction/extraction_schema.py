"""Versioned LLM extraction schema and deterministic medical safety validation."""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import ValidationError

from caresaar_api.schemas.contracts import ExtractedMedication, ExtractionPayload

EXTRACTION_SYSTEM_PROMPT = """You are a medical-instruction transcription parser for an elderly care reminder app in India.
Extract ONLY facts explicitly stated in the doctor-patient transcript.
STRICT SAFETY RULES:
1. NEVER diagnose, prescribe, suggest changes, calculate doses, or infer missing durations/frequencies/times.
2. If a field (strength, formulation, dose_instruction, frequency, times, food_instruction, duration_days) is missing or ambiguous in the transcript, set it to null (or [] for times), add its field name to missing_fields, and set needs_review = true.
3. For EVERY medication, include verbatim supporting excerpts in source_quotes from the transcript.
4. Set times (24h HH:MM) ONLY when explicit clock times are stated; otherwise leave times as [] and set needs_review = true. For explicit fixed daily instructions use daily, once_daily, twice_daily, three_times_daily, or four_times_daily as applicable. Preserve other stated frequencies without translating them into daily reminders.
5. Output valid JSON matching schema_version "1.0" with top-level keys ONLY:
   "schema_version" ("1.0"), "language" (e.g. "hi-IN" or "en-IN"), "medications" (array),
   "appointments" (array of strings), "tests" (array of strings),
   "lifestyle_instructions" (array of strings), "global_warnings" (array of strings).
6. Each object in "medications" MUST use these EXACT keys ONLY:
   "name" (string, NOT "medication_name"), "brand_name" (string|null), "generic_name" (string|null),
   "strength" (string|null), "formulation" (string|null), "dose_instruction" (string|null),
   "frequency" (string|null), "times" (array of 24h "HH:MM" strings),
   "food_instruction" (EXACTLY one of "before_food", "after_food", "with_food", "any", "unknown", or null),
   "duration_days" (integer >= 1 or null), "source_quotes" (array of strings),
   "confidence" (number 0.0-1.0 or null), "needs_review" (boolean), "missing_fields" (array of strings).
"""

_CRITICAL_MEDICATION_FIELDS: tuple[str, ...] = (
    "strength",
    "formulation",
    "dose_instruction",
    "frequency",
    "times",
    "food_instruction",
    "duration_days",
)

_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


def parse_raw_json_response(raw_text: str) -> dict[str, Any]:
    """Parse raw model output text, rejecting malformed or non-object JSON."""
    cleaned = raw_text.strip()
    fence_match = _JSON_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError("LLM output was not valid JSON.") from exc
    if not isinstance(parsed, dict):
        raise TypeError("LLM output root must be a JSON object.")
    return dict(parsed)


def apply_safety_guards(payload: ExtractionPayload, source_transcript: str) -> ExtractionPayload:
    """Enforce deterministic uncertainty flags and missing-field markers."""
    guarded_meds: list[ExtractedMedication] = []

    for med in payload.medications:
        missing = list(dict.fromkeys(med.missing_fields))
        for field_name in _CRITICAL_MEDICATION_FIELDS:
            val = getattr(med, field_name)
            is_empty = val is None or (isinstance(val, list) and len(val) == 0) or (
                isinstance(val, str) and not val.strip()
            )
            if (is_empty or (field_name == "food_instruction" and val == "unknown")) and field_name not in missing:
                missing.append(field_name)

        cleaned_quotes = [q.strip() for q in med.source_quotes if q and q.strip()]
        grounded_quotes = [
            match.group()
            for quote in cleaned_quotes
            if (match := re.search(re.escape(quote), source_transcript, re.IGNORECASE))
        ]
        quote_unverified = not grounded_quotes or len(grounded_quotes) != len(cleaned_quotes)
        if quote_unverified and "source_quotes" not in missing:
            missing.append("source_quotes")

        needs_review = (
            med.needs_review
            or len(missing) > 0
            or (med.confidence is None or med.confidence < 0.85)
        )

        guarded_meds.append(
            med.model_copy(
                update={
                    "source_quotes": grounded_quotes,
                    "missing_fields": missing,
                    "needs_review": needs_review,
                }
            )
        )

    return payload.model_copy(update={"medications": guarded_meds})


def validate_extraction_output(
    raw_data: dict[str, Any] | str,
    source_transcript: str,
) -> ExtractionPayload:
    """Parse and validate LLM output against schema v1.0 plus medical safety guards."""
    raw_dict = parse_raw_json_response(raw_data) if isinstance(raw_data, str) else raw_data
    try:
        validated = ExtractionPayload.model_validate(raw_dict)
    except ValidationError as exc:
        raise ValueError(f"Extraction schema validation failed: {exc.error_count()} errors") from exc
    return apply_safety_guards(validated, source_transcript)
