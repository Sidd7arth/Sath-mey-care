"""Caregiver settings and honest WhatsApp escalation status presenter."""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import uuid4

from caresaar.core.error.errors import ClientError, ErrorKind
from caresaar.core.network.api_client import (
    CaresaarApiClient,
    RemoteCaregiver,
    RemoteNotificationAttempt,
)
from caresaar.core.time.clock import utc_now
from caresaar.data.local.database import LocalDatabase
from caresaar.domain.model.models import E164_RE, CaregiverContact


def save_online_caregiver(
    api: CaresaarApiClient,
    patient_id: str,
    display_name: str,
    phone: str,
    opted_in: bool,
    existing: RemoteCaregiver | None,
) -> RemoteCaregiver:
    """Save consent on the backend before presenting it as active."""
    name, number = display_name.strip(), phone.strip()
    if not 1 <= len(name) <= 120 or not E164_RE.fullmatch(number):
        raise ClientError(ErrorKind.VALIDATION, "Enter a caregiver name and international phone number.")
    consent_at = None
    if opted_in:
        consent_at = (
            existing.whatsapp_opt_in_at
            if existing and existing.phone_e164 == number and existing.whatsapp_opt_in_at
            else utc_now()
        )
    return api.register_caregiver(patient_id, name, number, whatsapp_opt_in_at=consent_at)


def format_honest_notification_status(attempt: RemoteNotificationAttempt) -> str:
    """Distinguish API submission acceptance from provider-confirmed delivery."""
    prefix = "Mocked · " if attempt.mocked else ""
    if attempt.delivery_status:
        return prefix + f"Provider status: {attempt.delivery_status}"
    if attempt.request_status == "ACCEPTED":
        return prefix + "Alert submitted (delivery confirmation pending webhook)"
    reason = attempt.error_code or ""
    if reason == "schedule_inactive":
        return prefix + "Alert unavailable. The approved schedule is inactive."
    if reason == "no_primary_caregiver":
        return prefix + "Alert unavailable. No primary caregiver is registered."
    if reason == "whatsapp_opt_in_missing":
        return prefix + "Alert unavailable. The primary caregiver's WhatsApp opt-in is missing."
    if attempt.request_status == "PENDING":
        return prefix + "Submission unconfirmed. Awaiting provider status."
    if reason.startswith("whatsapp_missing_"):
        fields = {"token": "access token", "sender": "sender ID", "template": "approved template"}
        missing = [fields[k] for k in reason.removeprefix("whatsapp_missing_").split("_") if k in fields]
        if missing:
            return prefix + "WhatsApp unavailable. Missing " + ", ".join(missing) + "."
    return prefix + f"Alert failed ({reason or 'unknown_error'})"


@dataclass
class CaregiverSettingsState:
    caregiver: CaregiverContact | None = None
    attempts: list[RemoteNotificationAttempt] = field(default_factory=list)
    status_message: str | None = None
    error_message: str | None = None


class CaregiverPresenter:
    """Manages primary family caregiver setup and displays escalation statuses."""

    def __init__(self, db: LocalDatabase, api: CaresaarApiClient) -> None:
        self._db = db
        self._api = api
        self.state = CaregiverSettingsState()

    def save_primary_caregiver(
        self,
        *,
        patient_id: str,
        display_name: str,
        phone_e164: str,
        sync_to_backend: bool = True,
        whatsapp_opt_in: bool = False,
    ) -> CaregiverSettingsState:
        self.state.error_message = None
        self.state.status_message = None
        try:
            contact = CaregiverContact(
                id=str(uuid4()),
                patient_id=patient_id,
                display_name=display_name,
                phone_e164=phone_e164,
                is_primary=True,
                whatsapp_opt_in_at_utc=utc_now() if whatsapp_opt_in else None,
            )
        except ValueError as exc:
            self.state.error_message = str(exc)
            return self.state

        self._db.upsert_caregiver(contact)
        self.state.caregiver = contact
        if sync_to_backend:
            try:
                self._api.register_caregiver(
                    patient_id=patient_id,
                    display_name=display_name,
                    phone_e164=phone_e164,
                    is_primary=True,
                    whatsapp_opt_in_at=contact.whatsapp_opt_in_at_utc,
                )
                self.state.status_message = "Primary caregiver saved locally and synced."
            except ClientError as exc:
                self.state.status_message = (
                    f"Saved locally; backend sync deferred ({exc.message})."
                )
        else:
            self.state.status_message = "Primary caregiver saved locally."
        return self.state

    def refresh_notifications(self, patient_id: str) -> CaregiverSettingsState:
        self.state.error_message = None
        try:
            self.state.attempts = self._api.list_notifications(patient_id)
        except ClientError as exc:
            self.state.error_message = exc.message
        return self.state
