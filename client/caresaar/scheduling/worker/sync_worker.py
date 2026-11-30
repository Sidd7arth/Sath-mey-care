"""Deferred background worker evaluating overdue reminders and syncing outbox."""

from __future__ import annotations

from datetime import datetime, timedelta

from caresaar.core.time.clock import utc_now
from caresaar.data.local.database import LocalDatabase
from caresaar.data.sync.outbox_sync import ReminderSyncApi, SyncBatchOutcome, flush_outbox
from caresaar.domain.model.models import ReminderEvent, ReminderStatus
from caresaar.scheduling.state.state_machine import (
    EscalationPolicy,
    is_eligible_for_unconfirmed_escalation,
)


class ReminderSyncWorker:
    """Evaluates escalation eligibility and syncs local state to the backend."""

    def __init__(
        self,
        db: LocalDatabase,
        api: ReminderSyncApi | None = None,
        policy: EscalationPolicy | None = None,
    ) -> None:
        self._db = db
        self._api = api
        self._policy = policy or EscalationPolicy()

    def evaluate_overdue_events(
        self,
        patient_id: str,
        now_utc: datetime | None = None,
    ) -> list[ReminderEvent]:
        current = now_utc or utc_now()
        upcoming = self._db.list_upcoming_events(patient_id)
        escalated: list[ReminderEvent] = []
        for evt in upcoming:
            if is_eligible_for_unconfirmed_escalation(evt, current, self._policy):
                updated = self._db.mark_unconfirmed_atomic(evt.id, unconfirmed_at=current, policy=self._policy)
                if updated.status == ReminderStatus.UNCONFIRMED:
                    escalated.append(updated)
        return escalated

    def snooze_event(
        self,
        event_id: str,
        minutes: int | None = None,
        now_utc: datetime | None = None,
    ) -> ReminderEvent:
        current = now_utc or utc_now()
        delay = minutes if minutes is not None else self._policy.snooze_minutes
        return self._db.snooze_reminder_atomic(
            event_id=event_id,
            snooze_until_utc=current + timedelta(minutes=delay),
            now_utc=current,
        )

    def sync_pending(self) -> SyncBatchOutcome:
        if self._api is None:
            raise RuntimeError("A backend connection is required for sync.")
        return flush_outbox(self._db, self._api)
