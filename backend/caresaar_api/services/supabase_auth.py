"""Supabase email account registration, sign-in, and user verification."""

from __future__ import annotations

from typing import Annotated, Any, Literal, TypeVar
from uuid import UUID

import httpx
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field, ValidationError

from caresaar_api.config.settings import Settings, get_settings


class SupabaseUser(BaseModel):
    id: UUID
    role: Literal["authenticated"]


class SupabaseSession(BaseModel):
    access_token: str = Field(min_length=1, repr=False)
    refresh_token: str | None = Field(default=None, min_length=1, repr=False)
    user: SupabaseUser


class SupabaseRegistration(BaseModel):
    id: UUID | None = None
    user: SupabaseUser | None = None
    access_token: str | None = Field(default=None, min_length=1, repr=False)
    refresh_token: str | None = Field(default=None, min_length=1, repr=False)


T = TypeVar("T", bound=BaseModel)


class SupabaseAuth:
    def __init__(
        self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._url = settings.supabase_url
        self._public_key = settings.supabase_anon_key
        self._redirect_url = settings.supabase_auth_redirect_url
        self._transport = transport

    @property
    def configured(self) -> bool:
        return bool(self._url and self._public_key)

    async def sign_up(self, *, email: str, password: str) -> SupabaseSession | None:
        registration = await self._request(
            "POST",
            "/auth/v1/signup",
            SupabaseRegistration,
            rejected_message="Could not create the account. Check the email and password.",
            rejected_status=400,
            params={"redirect_to": self._redirect_url} if self._redirect_url else None,
            json={"email": email, "password": password},
        )
        if registration.access_token and registration.user:
            return SupabaseSession(
                access_token=registration.access_token,
                refresh_token=registration.refresh_token,
                user=registration.user,
            )
        if registration.access_token or (registration.id is None and registration.user is None):
            raise HTTPException(502, "The sign-up service returned an invalid response.")
        return None

    async def sign_in(self, *, email: str, password: str) -> SupabaseSession:
        return await self._request(
            "POST",
            "/auth/v1/token",
            SupabaseSession,
            rejected_message="Check your email and password and verify your account email.",
            params={"grant_type": "password"},
            json={"email": email, "password": password},
        )

    async def refresh_session(self, refresh_token: str) -> SupabaseSession:
        session = await self._request(
            "POST",
            "/auth/v1/token",
            SupabaseSession,
            rejected_message="Your session expired. Please sign in again.",
            params={"grant_type": "refresh_token"},
            json={"refresh_token": refresh_token},
        )
        if not session.refresh_token:
            raise HTTPException(502, "The sign-in service returned an invalid session.")
        return session

    async def get_user(self, token: str) -> SupabaseUser:
        return await self._request(
            "GET",
            "/auth/v1/user",
            SupabaseUser,
            rejected_message="Your session expired. Please sign in again.",
            headers={"Authorization": f"Bearer {token}"},
        )

    async def _request(
        self,
        method: str,
        path: str,
        model: type[T],
        *,
        rejected_message: str,
        rejected_status: int = 401,
        **kwargs: Any,
    ) -> T:
        if not self.configured:
            raise HTTPException(503, "Sign-in is not configured on this server.")
        try:
            origin = httpx.URL(self._url)
        except httpx.InvalidURL:
            raise HTTPException(503, "Sign-in is not configured on this server.") from None
        if not (
            origin.scheme == "https"
            and origin.host
            and not origin.userinfo
            and origin.raw_path == b"/"
            and not origin.fragment
        ):
            raise HTTPException(503, "Sign-in is not configured on this server.")

        try:
            async with httpx.AsyncClient(
                base_url=origin,
                headers={"apikey": self._public_key},
                timeout=8.0,
                transport=self._transport,
            ) as client:
                response = await client.request(method, path, **kwargs)
        except httpx.RequestError:
            raise HTTPException(503, "Could not reach the sign-in service.") from None

        if response.status_code in (400, 401, 403, 422):
            raise HTTPException(rejected_status, rejected_message)
        if response.status_code == 429:
            raise HTTPException(429, "Too many sign-in requests. Try again shortly.")
        if not response.is_success:
            raise HTTPException(503, "The sign-in service is unavailable.")
        try:
            return model.model_validate_json(response.content)
        except ValidationError:
            raise HTTPException(502, "The sign-in service returned an invalid response.") from None


def get_supabase_auth(settings: Annotated[Settings, Depends(get_settings)]) -> SupabaseAuth:
    return SupabaseAuth(settings)
