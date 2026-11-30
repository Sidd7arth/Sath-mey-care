"""Idempotent caregiver escalation orchestration service."""

from __future__ import annotations

from caresaar_api.repositories.consultation_repo import (
    BackendStateRepository,
    NotificationAttemptRecord,
)
from caresaar_api.services.notifications.whatsapp_adapter import (
    CaregiverAlertInput,
    CaregiverNotificationProvider,
)


class EscalationService:
    """Dispatches WhatsApp alerts strictly for eligible UNCONFIRMED reminders with idempotency."""

    def __init__(
        self,
        repo: BackendStateRepository,
        provider: CaregiverNotificationProvider,
    ) -> None:
        self._repo = repo
        self._provider = provider

    async def process_unconfirmed_event(
        self,
        event_id: str,
    ) -> NotificationAttemptRecord | None:
        key = f"wa_escalate:{event_id}"
        claim = self._repo.claim_whatsapp_attempt(event_id, key, mocked=self._provider.mocked)
        if claim is None:
            return self._repo.get_notification_attempt_by_key(key)
        attempt, caregiver = claim
        if caregiver is None:
            return attempt
        event = self._repo.get_reminder_event_by_id(event_id)
        submission = await self._provider.send_template(
            CaregiverAlertInput(
                recipient_phone_e164=caregiver.phone_e164,
                task_label="Unconfirmed reminder",
                scheduled_time_label=event.scheduled_local_time,
                idempotency_key=key,
            )
        )
        return self._repo.finish_whatsapp_attempt(
            attempt, submission.request_status, submission.provider_message_id, submission.error_code,
        )

    async def send_dev_test_message(
        self,
        *,
        phone_e164: str,
        task_label: str,
        scheduled_time_label: str,
        idempotency_key: str,
    ) -> tuple[bool, str | None, str | None, str | None]:
        sub = await self._provider.send_template(
            CaregiverAlertInput(
                recipient_phone_e164=phone_e164,
                task_label=task_label,
                scheduled_time_label=scheduled_time_label,
                idempotency_key=idempotency_key,
            )
        )
        return sub.accepted, sub.provider_message_id, sub.error_code, sub.error_message
