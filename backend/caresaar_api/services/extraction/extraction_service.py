"""Extraction service validating raw LLM responses against safety rules."""

from __future__ import annotations

from dataclasses import dataclass

from caresaar_api.schemas.contracts import ExtractionPayload
from caresaar_api.services.extraction.extraction_schema import validate_extraction_output
from caresaar_api.services.extraction.llm_adapter import (
    ExtractionInput,
    LanguageModelProvider,
    LlmProviderError,
)


@dataclass(frozen=True)
class ExtractionOutcome:
    payload: ExtractionPayload
    provider_name: str
    model_name: str


class ExtractionService:
    """Runs configurable LLM extraction and enforces strict medical safety validation."""

    def __init__(self, provider: LanguageModelProvider) -> None:
        self._provider = provider

    async def extract_instructions(
        self,
        transcript_text: str,
        language_hint: str,
    ) -> ExtractionOutcome:
        cleaned = transcript_text.strip()
        if not cleaned:
            raise LlmProviderError(
                "empty_transcript",
                "Cannot extract instructions from an empty transcript.",
            )

        raw = await self._provider.extract(
            ExtractionInput(transcript_text=cleaned, language_hint=language_hint)
        )
        try:
            validated = validate_extraction_output(raw.raw_payload, cleaned)
        except (TypeError, ValueError) as exc:
            raise LlmProviderError("llm_schema_invalid", str(exc)) from exc

        return ExtractionOutcome(
            payload=validated,
            provider_name=raw.provider_name,
            model_name=raw.model_name,
        )
