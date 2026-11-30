"""Meta WhatsApp Business Cloud API adapter for caregiver escalation templates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from caresaar_api.config.settings import Settings


@dataclass(frozen=True)
class CaregiverAlertInput:
    recipient_phone_e164: str
    task_label: str
    scheduled_time_label: str
    idempotency_key: str


@dataclass(frozen=True)
class NotificationSubmission:
    accepted: bool
    request_status: str  # ACCEPTED | FAILED
    provider_message_id: str | None = None
    error_code: str | None = None
    error_message: str | None = None


class CaregiverNotificationProvider(Protocol):
    mocked: bool
    async def send_template(self, data: CaregiverAlertInput) -> NotificationSubmission: ...


class WhatsAppCloudAdapter:
    """Sends approved template alerts via Meta WhatsApp Cloud API (backend-only token)."""

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self.mocked = isinstance(transport, httpx.MockTransport)
        self._settings = settings
        self._transport = transport
        self._timeout = timeout_seconds

    def is_configured(self) -> bool:
        return bool(
            self._settings.whatsapp_access_token
            and self._settings.whatsapp_phone_number_id
            and self._settings.whatsapp_template_name
        )

    async def send_template(self, data: CaregiverAlertInput) -> NotificationSubmission:
        missing = [
            label for label, value in (
                ("token", self._settings.whatsapp_access_token),
                ("sender", self._settings.whatsapp_phone_number_id),
                ("template", self._settings.whatsapp_template_name),
            ) if not value
        ]
        if missing:
            return NotificationSubmission(
                accepted=False,
                request_status="FAILED",
                error_code="whatsapp_missing_" + "_".join(missing),
                error_message="Meta WhatsApp Cloud API credentials or template are not configured.",
            )

        version = self._settings.whatsapp_api_version or "v21.0"
        phone_id = self._settings.whatsapp_phone_number_id
        url = f"https://graph.facebook.com/{version}/{phone_id}/messages"
        # Meta Graph API expects digits without leading '+'
        to_digits = data.recipient_phone_e164.lstrip("+")

        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "to": to_digits,
            "type": "template",
            "biz_opaque_callback_data": data.idempotency_key,
            "template": {
                "name": self._settings.whatsapp_template_name,
                "language": {"code": self._settings.whatsapp_template_language or "en"},
                "components": [
                    {
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": data.task_label},
                            {"type": "text", "text": data.scheduled_time_label},
                        ],
                    }
                ],
            },
        }

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {self._settings.whatsapp_access_token}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
        except httpx.TimeoutException:
            return NotificationSubmission(
                accepted=False,
                request_status="PENDING",
                error_code="whatsapp_timeout",
                error_message="WhatsApp API request timed out.",
            )
        except httpx.RequestError:
            return NotificationSubmission(
                accepted=False,
                request_status="PENDING",
                error_code="whatsapp_network_error",
                error_message="Unable to reach Meta WhatsApp Cloud API.",
            )

        if response.status_code >= 400:
            err_code = f"whatsapp_http_{response.status_code}"
            try:
                err_obj = response.json().get("error", {})
                if isinstance(err_obj, dict) and isinstance(err_obj.get("code"), int):
                    err_code = f"whatsapp_{err_obj['code']}"
            except ValueError:
                pass
            return NotificationSubmission(
                accepted=False,
                request_status="FAILED",
                error_code=err_code,
                error_message="WhatsApp Cloud API rejected the template notification.",
            )

        try:
            res_json = response.json()
        except ValueError:
            res_json = None
        messages = res_json.get("messages") if isinstance(res_json, dict) else None
        message_id = (messages[0].get("id") if isinstance(messages, list)
                      and messages and isinstance(messages[0], dict) else None)
        if not isinstance(message_id, str) or not message_id.strip():
            return NotificationSubmission(
                accepted=False,
                request_status="PENDING",
                error_code="whatsapp_missing_message_id",
                error_message="WhatsApp Cloud API did not return a provider message ID.",
            )

        return NotificationSubmission(
            accepted=True,
            request_status="ACCEPTED",
            provider_message_id=str(message_id),
        )
