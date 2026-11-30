"""Reminder lifecycle state machine and configurable retry/escalation policy."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from caresaar.domain.model.models import ReminderEvent, ReminderStatus

_ALLOWED_TRANSITIONS: dict[ReminderStatus, frozenset[ReminderStatus]] = {
    ReminderStatus.PENDING: frozenset(
        {
            ReminderStatus.ACKNOWLEDGED,
            ReminderStatus.SNOOZED,
            ReminderStatus.UNCONFIRMED,
            ReminderStatus.CANCELLED,
        }
    ),
    ReminderStatus.SNOOZED: frozenset(
        {
            ReminderStatus.ACKNOWLEDGED,
            ReminderStatus.SNOOZED,
            ReminderStatus.UNCONFIRMED,
            ReminderStatus.CANCELLED,
        }
    ),
    ReminderStatus.UNCONFIRMED: frozenset({ReminderStatus.ACKNOWLEDGED}),
    ReminderStatus.ACKNOWLEDGED: frozenset(),
    ReminderStatus.CANCELLED: frozenset(),
}


@dataclass(frozen=True)
class EscalationPolicy:
    initial_grace_minutes: int = 15
    retry_interval_minutes: int = 15
    max_retries: int = 2
    snooze_minutes: int = 15

    def escalation_deadline(self, scheduled_at_utc: datetime, snoozed_until: datetime | None = None) -> datetime:
        if snoozed_until is not None:
            return snoozed_until + timedelta(minutes=self.initial_grace_minutes)
        total_minutes = self.initial_grace_minutes + (self.retry_interval_minutes * self.max_retries)
        return scheduled_at_utc + timedelta(minutes=total_minutes)


def validate_transition(current: ReminderStatus, target: ReminderStatus) -> None:
    """Validate reminder state transition without allowing unsafe overrides."""
    if current == target and current == ReminderStatus.ACKNOWLEDGED:
        return  # idempotent ack
    if target not in _ALLOWED_TRANSITIONS[current]:
        raise ValueError(f"Invalid reminder transition: {current.value} -> {target.value}")


def is_eligible_for_unconfirmed_escalation(
    event: ReminderEvent,
    now_utc: datetime,
    policy: EscalationPolicy,
) -> bool:
    """Return True only when an active event exceeded retries/grace without acknowledgement."""
    if event.status in (
        ReminderStatus.ACKNOWLEDGED,
        ReminderStatus.CANCELLED,
        ReminderStatus.UNCONFIRMED,
    ):
        return False
    return now_utc >= policy.escalation_deadline(event.scheduled_at_utc, event.snoozed_until_utc)
