"""Optional Supabase PostgREST synchronization client using backend-only secret key."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from typing import Any

import httpx

from caresaar_api.config.settings import Settings
from caresaar_api.repositories.consultation_repo import BackendStateRepository

logger = logging.getLogger("caresaar_api.supabase")


class SupabaseCloudSyncAdapter:
    """Thin REST adapter mirroring confirmed records & reminder events to Supabase when configured."""

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._timeout = timeout_seconds

    def is_configured(self) -> bool:
        try:
            url = httpx.URL(self._settings.supabase_url)
        except httpx.InvalidURL:
            return False
        return bool(
            url.scheme == "https" and url.host and not url.userinfo and not url.fragment
            and url.raw_path == b"/" and self._settings.supabase_service_role_key
        )

    def _headers(self) -> dict[str, str]:
        key = self._settings.supabase_service_role_key
        headers = {
            "apikey": key,
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates,return=minimal",
        }
        if not key.startswith("sb_secret_"):
            headers["Authorization"] = f"Bearer {key}"
        return headers

    async def upsert_rows(self, table: str, rows: list[dict[str, Any]], on_conflict: str = "id") -> bool:
        if not self.is_configured() or not rows:
            return False
        base = self._settings.supabase_url.rstrip("/")
        url = f"{base}/rest/v1/{table}?on_conflict={on_conflict}"
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                response = await client.post(url, headers=self._headers(), json=rows)
            if not response.is_success:
                logger.warning(
                    "Supabase upsert rejected",
                    extra={"table": table, "status_code": response.status_code},
                )
                return False
            return True
        except httpx.RequestError:
            logger.warning("Supabase upsert unreachable", extra={"table": table})
            return False

    async def drain(self, repo: BackendStateRepository) -> None:
        """Write current outbox rows. Keep failures queued and preserve concurrent updates."""
        if not self.is_configured():
            return
        for entity_type, entity_id, revision in repo.pending_cloud_sync():
            synced = True
            for table, rows in repo.cloud_sync_rows(entity_type, entity_id).items():
                if rows and not await self.upsert_rows(table, rows):
                    synced = False
                    break
            repo.finish_cloud_sync(entity_type, entity_id, revision, synced=synced)

    async def run(self, repo: BackendStateRepository) -> None:
        if self._settings.auth_mode != "supabase" or not self.is_configured():
            return
        while True:
            try:
                await self.drain(repo)
            except sqlite3.Error:
                logger.warning("Could not read or update the Supabase outbox")
            await asyncio.sleep(15)
