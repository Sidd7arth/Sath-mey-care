"""Controller handling caregiver configuration, WhatsApp test alerts, and webhook updates."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException, status

from caresaar_api.config.settings import Settings
from caresaar_api.middleware.auth import AuthenticatedActor
from caresaar_api.repositories.consultation_repo import BackendStateRepository, CaregiverRecord
from caresaar_api.schemas.caregivers import (
    CaregiverResponse,
    NotificationAttemptResponse,
    WhatsAppTestRequest,
    WhatsAppTestResponse,
    WhatsAppWebhookAck,
)
from caresaar_api.schemas.contracts import CaregiverCreate
from caresaar_api.services.notifications.escalation_service import EscalationService

logger = logging.getLogger("caresaar_api.caregivers")


def _to_caregiver_response(rec: CaregiverRecord) -> CaregiverResponse:
    return CaregiverResponse(
        id=UUID(rec.id),
        patient_id=UUID(rec.patient_id),
        display_name=rec.display_name,
        phone_e164=rec.phone_e164,
        is_primary=rec.is_primary,
        whatsapp_opt_in_at=rec.whatsapp_opt_in_at,
        created_at=rec.created_at,
    )


class CaregiverController:
    """Coordinates primary caregiver registration and WhatsApp Cloud API escalation."""

    def __init__(
        self,
        repo: BackendStateRepository,
        escalation_service: EscalationService,
        settings: Settings,
    ) -> None:
        self._repo = repo
        self._escalation = escalation_service
        self._settings = settings

    def upsert_caregiver(
        self,
        body: CaregiverCreate,
        actor: AuthenticatedActor,
    ) -> CaregiverResponse:
        rec = self._repo.upsert_caregiver(body, actor.user_id)
        logger.info(
            "Updated primary caregiver",
            extra={"patient_id": rec.patient_id, "caregiver_id": rec.id},
        )
        return _to_caregiver_response(rec)

    def get_primary_caregiver(
        self,
        patient_id: str,
        actor: AuthenticatedActor,
    ) -> CaregiverResponse:
        rec = self._repo.get_primary_caregiver(patient_id, actor.user_id)
        if rec is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No primary caregiver configured for this patient.",
            )
        return _to_caregiver_response(rec)

    def list_notification_attempts(
        self,
        patient_id: str,
        actor: AuthenticatedActor,
    ) -> list[NotificationAttemptResponse]:
        attempts = self._repo.list_notification_attempts_for_patient(patient_id, actor.user_id)
        return [
            NotificationAttemptResponse(
                mocked=a.mocked,
                id=UUID(a.id),
                reminder_event_id=UUID(a.reminder_event_id),
                channel=a.channel,
                provider_message_id=a.provider_message_id,
                request_status=a.request_status,
                delivery_status=a.delivery_status,
                attempted_at=a.attempted_at,
                error_code=a.error_code,
            )
            for a in attempts
        ]

    async def send_whatsapp_test(
        self,
        body: WhatsAppTestRequest,
        actor: AuthenticatedActor,
    ) -> WhatsAppTestResponse:
        if self._settings.app_env == "production":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Development WhatsApp test endpoint is disabled in production.",
            )
        patient_id = str(body.patient_id)
        self._repo.assert_patient_access(patient_id, actor.user_id)
        caregiver = self._repo.get_primary_caregiver_internal(patient_id)
        if caregiver is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Register a primary caregiver before testing WhatsApp.",
            )

        if caregiver.whatsapp_opt_in_at is None:
            raise HTTPException(409, "WhatsApp opt-in is missing for the primary caregiver.")

        accepted, msg_id, err_code, err_msg = await self._escalation.send_dev_test_message(
            phone_e164=caregiver.phone_e164,
            task_label=body.task_label,
            scheduled_time_label=body.scheduled_time_label,
            idempotency_key=f"dev_test:{uuid4()}",
        )
        if not accepted:
            code = (
                status.HTTP_503_SERVICE_UNAVAILABLE
                if err_code and err_code.startswith("whatsapp_missing_")
                else status.HTTP_502_BAD_GATEWAY
            )
            raise HTTPException(
                status_code=code,
                detail=err_msg or "WhatsApp test send failed.",
            )
        return WhatsAppTestResponse(
            accepted=True,
            request_status="ACCEPTED",
            provider_message_id=msg_id,
        )

    def verify_webhook(self, mode: str | None, token: str | None, challenge: str | None) -> str:
        expected = self._settings.whatsapp_webhook_verify_token
        if not expected or mode != "subscribe" or token != expected or not challenge:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Webhook verification failed.",
            )
        return challenge

    def process_webhook(self, body: bytes, signature: str | None) -> WhatsAppWebhookAck:
        secret = self._settings.whatsapp_app_secret
        if not secret:
            raise HTTPException(503, "WhatsApp webhook signing secret is unavailable.")
        expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        if not signature or not hmac.compare_digest(expected.encode(), signature.encode()):
            raise HTTPException(403, "Invalid WhatsApp webhook signature.")
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError):
            raise HTTPException(422, "Invalid WhatsApp webhook body.") from None
        if not isinstance(payload, dict):
            raise HTTPException(422, "Invalid WhatsApp webhook body.")
        entries = payload.get("entry", [])
        processed = 0
        details: list[dict[str, Any]] = []
        if not isinstance(entries, list):
            return WhatsAppWebhookAck(processed_statuses=0)

        for entry in entries:
            if not isinstance(entry, dict):
                continue
            changes = entry.get("changes")
            if not isinstance(changes, list):
                continue
            for change in changes:
                value = change.get("value", {}) if isinstance(change, dict) else {}
                if not isinstance(value, dict) or not isinstance(value.get("statuses"), list):
                    continue
                for st in value["statuses"]:
                    if not isinstance(st, dict):
                        continue
                    msg_id = st.get("id")
                    st_val = st.get("status")
                    if isinstance(msg_id, str) and st_val in ("sent", "delivered", "read", "failed"):
                        key = st.get("biz_opaque_callback_data")
                        updated = self._repo.update_notification_delivery_status(
                            msg_id, st_val, key if isinstance(key, str) else None
                        )
                        if updated is not None:
                            processed += 1
                            details.append({"message_id": msg_id, "delivery_status": st_val})
        logger.info("Processed WhatsApp webhook callback", extra={"processed": processed})
        return WhatsAppWebhookAck(
            processed_statuses=processed,
            raw_entries_seen=len(entries),
            details=details,
        )
