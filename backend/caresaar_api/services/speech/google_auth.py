"""Build authentication headers for Google Cloud speech API requests."""

import json
from pathlib import Path

from google.auth.credentials import Credentials
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials as UserCredentials

_CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"


def google_speech_auth_headers(
    credentials_path: str, access_token_override: str | None = None
) -> dict[str, str]:
    if access_token_override:
        return {"Authorization": f"Bearer {access_token_override}"}

    with Path(credentials_path).open(encoding="utf-8") as credential_file:
        config = json.load(credential_file)
    credential_type = config.get("type") if isinstance(config, dict) else None

    credentials: Credentials
    scopes = [_CLOUD_PLATFORM_SCOPE]
    if credential_type == "service_account":
        credentials = service_account.Credentials.from_service_account_info(config, scopes=scopes)
    elif credential_type == "authorized_user":
        credentials = UserCredentials.from_authorized_user_info(config, scopes=scopes)
    else:
        raise ValueError("Expected Google Cloud service account or local user credentials.")
    credentials.refresh(GoogleAuthRequest())
    if not credentials.token:
        raise RuntimeError("Could not obtain a Google Cloud access token.")
    headers: dict[str, str] = {}
    credentials.apply(headers)
    return headers
