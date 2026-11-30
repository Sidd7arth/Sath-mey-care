"""Configurable LLM provider adapters for structured extraction."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from google import genai
from google.genai import errors, types

from caresaar_api.config.settings import Settings
from caresaar_api.schemas.contracts import ExtractionPayload
from caresaar_api.services.extraction.extraction_schema import (
    EXTRACTION_SYSTEM_PROMPT,
    parse_raw_json_response,
)


def clean_schema_for_gemini(node: Any) -> Any:
    """Recursively strip `additionalProperties` so Pydantic JSON schemas work in Gemini."""
    if isinstance(node, dict):
        return {
            k: clean_schema_for_gemini(v)
            for k, v in node.items()
            if k != "additionalProperties"
        }
    if isinstance(node, list):
        return [clean_schema_for_gemini(item) for item in node]
    return node


@dataclass(frozen=True)
class ExtractionInput:
    transcript_text: str
    language_hint: str = "hi-IN"


@dataclass(frozen=True)
class RawExtractionResult:
    raw_payload: dict[str, Any]
    provider_name: str
    model_name: str


class LanguageModelProvider(Protocol):
    async def extract(self, data: ExtractionInput) -> RawExtractionResult: ...


class LlmProviderError(RuntimeError):
    """Safe error raised when an LLM provider is unconfigured, times out, or rejects input."""

    def __init__(self, code: str, message: str, *, upstream_status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.upstream_status = upstream_status


class GeminiLlmAdapter:
    """Gemini structured JSON extraction adapter using `google-genai`."""

    def __init__(
        self,
        settings: Settings,
        client: genai.Client | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self._settings = settings
        self._client = client
        self._timeout = timeout_seconds

    def is_configured(self) -> bool:
        return bool(self._settings.llm_api_key or self._client is not None)

    async def extract(self, data: ExtractionInput) -> RawExtractionResult:
        if not self.is_configured():
            raise LlmProviderError("llm_unconfigured", "LLM API key is not configured.")
        model_name = self._settings.llm_model or "gemini-3.5-flash-lite"
        prompt = (
            f"Language hint: {data.language_hint}\n"
            f"Transcript:\n{data.transcript_text}"
        )
        try:
            config = types.GenerateContentConfig(
                system_instruction=EXTRACTION_SYSTEM_PROMPT,
                temperature=0.0,
                response_mime_type="application/json",
                response_json_schema=clean_schema_for_gemini(ExtractionPayload.model_json_schema()),
            )
            async with AsyncExitStack() as stack, asyncio.timeout(self._timeout):
                if self._client is None:
                    client = stack.enter_context(genai.Client(api_key=self._settings.llm_api_key))
                    api = await stack.enter_async_context(client.aio)
                else:
                    api = self._client.aio
                for attempt in range(2):
                    try:
                        response = await api.models.generate_content(
                            model=model_name, contents=prompt, config=config,
                        )
                        break
                    except errors.APIError as exc:
                        # Gemini explicitly declined the request. No candidates have been saved.
                        if attempt or exc.code != 503:
                            raise
                        await asyncio.sleep(1)
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise LlmProviderError("llm_timeout", "Medicine review timed out. Try again.") from exc
        except errors.APIError as exc:
            if exc.code == 429:
                code = "llm_rate_limited"
                message = "Gemini's request limit was reached. Try again later."
            elif exc.code in (401, 403):
                code = "llm_access_denied"
                message = "Gemini denied Caresaar access. Ask the app team to check its API key."
            elif exc.code == 404:
                code = "llm_model_unavailable"
                message = "Caresaar's Gemini model is unavailable. Ask the app team to check it."
            elif exc.code in (408, 504):
                code, message = "llm_timeout", "Medicine review timed out. Try again."
            elif exc.code >= 500:
                code = "llm_upstream_unavailable"
                message = "Gemini is temporarily unavailable. Try medicine review again later."
            else:
                code = "llm_provider_error"
                message = "Gemini rejected the review request. Ask the app team to check it."
            raise LlmProviderError(code, message, upstream_status=exc.code) from exc
        except (httpx.RequestError, OSError) as exc:
            raise LlmProviderError(
                "llm_network_error", "Caresaar could not reach Gemini. Try again later."
            ) from exc
        except Exception as exc:
            raise LlmProviderError(
                "llm_provider_error",
                "Caresaar could not read a review from Gemini. Try again or contact the app team.",
            ) from exc

        text = getattr(response, "text", None) or ""
        if not text.strip():
            raise LlmProviderError("llm_empty_output", "LLM returned an empty extraction.")
        try:
            parsed = parse_raw_json_response(text)
        except (ValueError, TypeError) as exc:
            raise LlmProviderError("llm_malformed_json", str(exc)) from exc

        return RawExtractionResult(
            raw_payload=parsed,
            provider_name="gemini",
            model_name=model_name,
        )


class OpenAICompatibleLlmAdapter:
    """OpenAI-compatible `/chat/completions` JSON extraction adapter via httpx."""

    def __init__(
        self,
        settings: Settings,
        endpoint_url: str = "https://api.openai.com/v1/chat/completions",
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self._settings = settings
        self._endpoint_url = endpoint_url
        self._transport = transport
        self._timeout = timeout_seconds

    async def extract(self, data: ExtractionInput) -> RawExtractionResult:
        if not self._settings.llm_api_key:
            raise LlmProviderError("llm_unconfigured", "LLM API key is not configured.")
        model_name = self._settings.llm_model or "gpt-4o-mini"
        body = {
            "model": model_name,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": f"Language hint: {data.language_hint}\nTranscript:\n{data.transcript_text}",
                },
            ],
        }
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    self._endpoint_url,
                    headers={
                        "Authorization": f"Bearer {self._settings.llm_api_key}",
                        "Content-Type": "application/json",
                    },
                    json=body,
                )
        except httpx.TimeoutException as exc:
            raise LlmProviderError("llm_timeout", "Extraction request timed out.") from exc
        except httpx.RequestError as exc:
            raise LlmProviderError("llm_network_error", "Could not reach LLM provider.") from exc

        if response.status_code == 429:
            raise LlmProviderError("llm_rate_limited", "LLM quota/rate limit reached.")
        if response.status_code >= 400:
            raise LlmProviderError("llm_provider_error", "LLM provider rejected request.")

        payload = response.json()
        choices = payload.get("choices", [])
        content = choices[0].get("message", {}).get("content", "") if choices else ""
        try:
            parsed = parse_raw_json_response(str(content))
        except (ValueError, TypeError) as exc:
            raise LlmProviderError("llm_malformed_json", str(exc)) from exc

        return RawExtractionResult(
            raw_payload=parsed,
            provider_name="openai_compatible",
            model_name=model_name,
        )


def build_llm_provider(settings: Settings) -> LanguageModelProvider:
    """Select configured LLM provider adapter based on backend settings."""
    provider = settings.llm_provider.strip().lower()
    if provider == "openai_compatible":
        return OpenAICompatibleLlmAdapter(settings)
    return GeminiLlmAdapter(settings)
