"""Authentication dependency supporting Supabase HS256 JWT and isolated dev-local auth."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Header, HTTPException, status

from caresaar_api.config.settings import Settings, get_settings
from caresaar_api.services.supabase_auth import SupabaseAuth, get_supabase_auth


@dataclass(frozen=True)
class AuthenticatedActor:
    """Verified caller identity used for patient/caregiver authorization."""

    user_id: str
    auth_mode: str
    role: str = "authenticated"


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def verify_hs256_jwt(token: str, secret: str, now_ts: int | None = None) -> dict[str, Any]:
    """Verify a Supabase HS256 JWT token without external dependencies."""
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is not configured.",
        )
    parts = token.split(".")
    if len(parts) != 3:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Malformed bearer token.")

    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64))
        payload = json.loads(_b64url_decode(payload_b64))
        actual_sig = _b64url_decode(sig_b64)
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid bearer token.") from exc

    if not isinstance(header, dict) or not isinstance(payload, dict):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid bearer token.")
    if header.get("alg") != "HS256":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unsupported JWT algorithm.")

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(actual_sig, expected_sig):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token signature.")

    current_time = int(time.time()) if now_ts is None else now_ts
    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or int(exp) <= current_time:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token has expired.")

    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token missing subject.")

    return dict(payload)


async def require_authenticated_actor(
    settings: Annotated[Settings, Depends(get_settings)],
    supabase_auth: Annotated[SupabaseAuth, Depends(get_supabase_auth)],
    authorization: str | None = Header(default=None),
    x_dev_user_id: str | None = Header(default=None),
) -> AuthenticatedActor:
    """Resolve and verify the current authenticated user for protected routes."""
    if settings.auth_mode == "dev_local":
        if settings.app_env != "development":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Local authentication requires a development server.",
            )
        if authorization and authorization.lower().startswith("bearer dev:"):
            user_id = authorization[len("bearer dev:") :].strip()
            if user_id:
                return AuthenticatedActor(user_id=user_id, auth_mode="dev_local")
        if x_dev_user_id and x_dev_user_id.strip():
            return AuthenticatedActor(user_id=x_dev_user_id.strip(), auth_mode="dev_local")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing development bearer token (Bearer dev:<user_id>).",
        )

    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization Bearer token.",
        )
    token = authorization[7:].strip()
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token.")
    if supabase_auth.configured:
        user = await supabase_auth.get_user(token)
        return AuthenticatedActor(user_id=str(user.id), auth_mode="supabase", role=user.role)
    claims = verify_hs256_jwt(token, settings.supabase_jwt_secret)
    return AuthenticatedActor(
        user_id=str(claims["sub"]),
        auth_mode="supabase",
        role=str(claims.get("role", "authenticated")),
    )
