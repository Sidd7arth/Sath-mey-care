"""Typed backend configuration loaded strictly from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Literal

import httpx
from dotenv import load_dotenv

AppEnv = Literal["development", "staging", "production"]
AuthMode = Literal["dev_local", "supabase"]

_VALID_ENVS: set[str] = {"development", "staging", "production"}
_VALID_AUTH_MODES: set[str] = {"dev_local", "supabase"}


def _clean_env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _parse_origins(raw: str) -> tuple[str, ...]:
    if not raw:
        return ()
    return tuple(origin.strip() for origin in raw.split(",") if origin.strip())


def _parse_language_codes(raw: str) -> tuple[str, ...]:
    if not raw:
        return ("hi-IN", "en-IN")
    return tuple(code.strip() for code in raw.split(",") if code.strip())


def _resolve_credentials_path(raw: str, repo_root: Path) -> str:
    if not raw:
        return ""
    candidate = Path(raw)
    if candidate.is_file():
        return str(candidate.resolve())
    rel_candidate = repo_root / raw
    if rel_candidate.is_file():
        return str(rel_candidate.resolve())
    if raw.startswith(("caresaar/", "caresaar\\")):
        trimmed = repo_root / raw.split("/", 1)[-1].split("\\", 1)[-1]
        if trimmed.is_file():
            return str(trimmed.resolve())
    return raw


@dataclass(frozen=True)
class Settings:
    """Backend application settings. Secrets stay backend-only and are masked in repr."""

    app_env: AppEnv = "development"
    port: int = 8000
    public_app_origins: tuple[str, ...] = ("http://localhost:8000",)
    auth_mode: AuthMode = "dev_local"
    supabase_jwt_secret: str = field(default="", repr=False)

    supabase_url: str = ""
    supabase_anon_key: str = field(default="", repr=False)
    supabase_service_role_key: str = field(default="", repr=False)
    supabase_auth_redirect_url: str = ""

    google_cloud_project_id: str = ""
    google_application_credentials: str = field(default="", repr=False)
    google_stt_language_codes: tuple[str, ...] = ("hi-IN", "en-IN")

    llm_provider: str = "gemini"
    llm_api_key: str = field(default="", repr=False)
    llm_model: str = ""

    whatsapp_access_token: str = field(default="", repr=False)
    whatsapp_phone_number_id: str = ""
    whatsapp_api_version: str = "v21.0"
    whatsapp_template_name: str = ""
    whatsapp_template_language: str = "en"
    whatsapp_app_secret: str = field(default="", repr=False)
    whatsapp_webhook_verify_token: str = field(default="", repr=False)

    medicine_search_provider: str = "DEMO"
    medicine_search_api_key: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        redirect = self.supabase_auth_redirect_url
        if not redirect:
            return
        message = (
            "SUPABASE_AUTH_REDIRECT_URL must be an HTTPS URL without credentials, query, or fragment"
        )
        try:
            url = httpx.URL(redirect)
        except httpx.InvalidURL:
            raise ValueError(message) from None
        if (
            url.scheme != "https"
            or not url.host
            or url.userinfo
            or any(character in redirect for character in "?#")
        ):
            raise ValueError(message)

    def integration_readiness(self) -> dict[str, str]:
        """Return safe configuration status labels without leaking secret values."""
        return {
            "supabase": "configured"
            if bool(self.supabase_url and self.supabase_service_role_key)
            else "unconfigured",
            "google_stt": "configured"
            if bool(self.google_cloud_project_id and self.google_application_credentials
                    and Path(self.google_application_credentials).is_file())
            else "unconfigured",
            "google_tts": "configured"
            if bool(self.google_cloud_project_id and self.google_application_credentials
                    and Path(self.google_application_credentials).is_file())
            else "unconfigured",
            "llm": "configured"
            if bool(self.llm_provider and self.llm_api_key)
            else "unconfigured",
            "medicine_search": "demo_mode"
            if self.medicine_search_provider.lower() == "demo" and self.app_env == "development"
            else ("configured" if self.medicine_search_provider.lower() == "openfda" else "unconfigured"),
            "whatsapp": "configured"
            if bool(
                self.whatsapp_access_token
                and self.whatsapp_phone_number_id
                and self.whatsapp_template_name
            )
            else "unconfigured",
        }


def load_settings(env_file: Path | None = None) -> Settings:
    """Load settings from optional `.env` file and process environment."""
    repo_root = Path(__file__).resolve().parents[3]
    if env_file is not None:
        load_dotenv(dotenv_path=env_file, override=False)
    else:
        repo_env = repo_root / ".env"
        if repo_env.exists():
            load_dotenv(dotenv_path=repo_env, override=False)

    raw_env = (_clean_env("APP_ENV") or _clean_env("NODE_ENV", "development")).lower()
    if raw_env not in _VALID_ENVS:
        raise ValueError("APP_ENV must be development, staging, or production")
    app_env: AppEnv = raw_env  # type: ignore[assignment]

    raw_auth = _clean_env("AUTH_MODE", "dev_local").lower()
    if raw_auth not in _VALID_AUTH_MODES:
        raise ValueError("AUTH_MODE must be dev_local or supabase")
    auth_mode: AuthMode = raw_auth  # type: ignore[assignment]
    if app_env != "development" and auth_mode == "dev_local":
        raise ValueError("AUTH_MODE=dev_local requires APP_ENV=development")

    port_str = _clean_env("PORT", "8000")
    try:
        port = int(port_str)
    except ValueError as exc:
        raise ValueError(f"Invalid PORT value: {port_str}") from exc

    supabase_anon = _clean_env("SUPABASE_ANON_KEY") or _clean_env("SUPABASE_PUBLISHABLE_KEY")
    supabase_service = _clean_env("SUPABASE_SERVICE_ROLE_KEY") or _clean_env("SUPABASE_SECRET_KEY")
    creds_path = _resolve_credentials_path(
        _clean_env("GOOGLE_APPLICATION_CREDENTIALS"),
        repo_root,
    )

    return Settings(
        app_env=app_env,
        port=port,
        public_app_origins=_parse_origins(_clean_env("PUBLIC_APP_ORIGIN", "http://localhost:8000")),
        auth_mode=auth_mode,
        supabase_jwt_secret=_clean_env("SUPABASE_JWT_SECRET"),
        supabase_url=_clean_env("SUPABASE_URL"),
        supabase_anon_key=supabase_anon,
        supabase_service_role_key=supabase_service,
        supabase_auth_redirect_url=_clean_env("SUPABASE_AUTH_REDIRECT_URL"),
        google_cloud_project_id=_clean_env("GOOGLE_CLOUD_PROJECT_ID"),
        google_application_credentials=creds_path,
        google_stt_language_codes=_parse_language_codes(
            _clean_env("GOOGLE_STT_LANGUAGE_CODES", "hi-IN,en-IN")
        ),
        llm_provider=_clean_env("LLM_PROVIDER", "gemini"),
        llm_api_key=_clean_env("LLM_API_KEY"),
        llm_model=_clean_env("LLM_MODEL"),
        whatsapp_access_token=_clean_env("WHATSAPP_ACCESS_TOKEN"),
        whatsapp_phone_number_id=_clean_env("WHATSAPP_PHONE_NUMBER_ID"),
        whatsapp_api_version=_clean_env("WHATSAPP_API_VERSION", "v21.0"),
        whatsapp_template_name=_clean_env("WHATSAPP_TEMPLATE_NAME"),
        whatsapp_template_language=_clean_env("WHATSAPP_TEMPLATE_LANGUAGE", "en"),
        whatsapp_app_secret=_clean_env("WHATSAPP_APP_SECRET"),
        whatsapp_webhook_verify_token=_clean_env("WHATSAPP_WEBHOOK_VERIFY_TOKEN"),
        medicine_search_provider=_clean_env("MEDICINE_SEARCH_PROVIDER", "DEMO"),
        medicine_search_api_key=_clean_env("MEDICINE_SEARCH_API_KEY"),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance for FastAPI dependency injection."""
    return load_settings()
