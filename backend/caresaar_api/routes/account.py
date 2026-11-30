"""Email registration and sign-in routes."""

from base64 import b64encode
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import ConfigDict, Field, SecretStr

from caresaar_api.config.settings import Settings, get_settings
from caresaar_api.middleware.rate_limit import SlidingWindowRateLimiter
from caresaar_api.schemas.contracts import StrictModel
from caresaar_api.services.supabase_auth import SupabaseAuth, get_supabase_auth

router = APIRouter(prefix="/api/v1/auth", tags=["account"])
_limiter = SlidingWindowRateLimiter(max_requests=10, window_seconds=60)

_CONFIRMATION_SCRIPT = """
const query = new URLSearchParams(location.search);
const fragment = new URLSearchParams(location.hash.slice(1));
if ([query, fragment].some(params => params.has('error') || params.has('error_code'))) {
    document.getElementById('confirmation-error').hidden = false;
}
if (location.search || location.hash) {
    history.replaceState(null, '', location.pathname);
}
"""
_CONFIRMATION_SCRIPT_HASH = b64encode(sha256(_CONFIRMATION_SCRIPT.encode()).digest()).decode("ascii")


@router.get("/confirmed", response_class=HTMLResponse)
async def email_confirmation_landing() -> HTMLResponse:
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Caresaar email confirmation</title>
</head>
<body>
    <main>
        <h1>Caresaar email confirmation</h1>
        <p id="confirmation-error" hidden>This confirmation link could not be used.</p>
        <p>Return to the Caresaar app and tap <strong>Sign in</strong>.</p>
        <p>If your email is still unconfirmed, try the link in your latest confirmation email.</p>
    </main>
    <script>{_CONFIRMATION_SCRIPT}</script>
</body>
</html>""",
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": (
                f"default-src 'none'; script-src 'sha256-{_CONFIRMATION_SCRIPT_HASH}'; "
                "base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
            ),
        },
    )


class SignInRequest(StrictModel):
    model_config = ConfigDict(str_strip_whitespace=False)
    email: str = Field(min_length=3, max_length=254, repr=False)
    password: SecretStr = Field(min_length=1, max_length=256)


class SignInResponse(StrictModel):
    user_id: UUID
    access_token: str = Field(repr=False)
    refresh_token: str | None = Field(default=None, repr=False)


class SessionRefreshRequest(StrictModel):
    refresh_token: SecretStr = Field(min_length=1, max_length=4096)


@router.post("/sign-in", response_model=SignInResponse)
async def sign_in(
    body: SignInRequest,
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
    auth: Annotated[SupabaseAuth, Depends(get_supabase_auth)],
) -> SignInResponse:
    if settings.auth_mode != "supabase":
        raise HTTPException(503, "Sign-in is not configured on this server.")
    _limiter.check(request.client.host if request.client else "unknown")
    session = await auth.sign_in(email=body.email.strip(), password=body.password.get_secret_value())
    response.headers["Cache-Control"] = "no-store"
    return SignInResponse(
        user_id=session.user.id, access_token=session.access_token, refresh_token=session.refresh_token
    )


@router.post("/sign-up", response_model=SignInResponse | None)
async def sign_up(
    body: SignInRequest,
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
    auth: Annotated[SupabaseAuth, Depends(get_supabase_auth)],
) -> SignInResponse | None:
    if settings.auth_mode != "supabase":
        raise HTTPException(503, "Account creation is not configured on this server.")
    _limiter.check(f"sign-up:{request.client.host if request.client else 'unknown'}")
    session = await auth.sign_up(email=body.email.strip(), password=body.password.get_secret_value())
    response.headers["Cache-Control"] = "no-store"
    if session is None:
        return None
    return SignInResponse(
        user_id=session.user.id, access_token=session.access_token, refresh_token=session.refresh_token
    )


@router.post("/refresh", response_model=SignInResponse)
async def refresh_session(
    body: SessionRefreshRequest,
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
    auth: Annotated[SupabaseAuth, Depends(get_supabase_auth)],
) -> SignInResponse:
    if settings.auth_mode != "supabase":
        raise HTTPException(503, "Sign-in is not configured on this server.")
    _limiter.check(f"refresh:{request.client.host if request.client else 'unknown'}")
    session = await auth.refresh_session(body.refresh_token.get_secret_value())
    response.headers["Cache-Control"] = "no-store"
    return SignInResponse(
        user_id=session.user.id, access_token=session.access_token, refresh_token=session.refresh_token
    )
