"""Transactional outbox synchronization and retry worker."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

from caresaar.core.error.errors import ClientError, ErrorKind
from caresaar.data.local.database import LocalDatabase


@dataclass(frozen=True)
class SyncBatchOutcome:
    attempted: int
    synced: int
    failed: int


class ReminderSyncApi(Protocol):
    def sync_reminder_events(self, events: list[dict[str, Any]]) -> dict[str, Any]: ...


def flush_outbox(db: LocalDatabase, api: ReminderSyncApi) -> SyncBatchOutcome:
    """Drain pending local reminder outbox events idempotently when online."""
    pending = db.list_pending_outbox()
    if not pending:
        return SyncBatchOutcome(attempted=0, synced=0, failed=0)

    event_ops = [op for op in pending if op.operation_type == "reminder_event_sync"]
    if not event_ops:
        return SyncBatchOutcome(attempted=0, synced=0, failed=0)

    # Send the latest saved action per occurrence so a queued unconfirmed snapshot
    # cannot alert ahead of an acknowledgement saved offline before reconnect.
    groups: dict[str, list[str]] = {}
    latest: dict[str, dict[str, Any]] = {}
    for op in event_ops:
        payload = json.loads(op.payload_json)
        eid = payload["event_id"]
        groups.setdefault(eid, []).append(op.operation_id)
        latest[eid] = payload
    events = list(latest.values())
    synced = 0
    for index in range(0, len(events), 200):
        batch = events[index : index + 200]
        ops = [op_id for item in batch for op_id in groups[item["event_id"]]]
        try:
            result = api.sync_reminder_events(batch)
            receipts = result.get("events")
            if (
                not isinstance(receipts, list)
                or len(receipts) != len(batch)
                or {
                    r["id"]
                    for r in receipts
                    if isinstance(r, dict) and isinstance(r.get("id"), str)
                }
                != {item["event_id"] for item in batch}
            ):
                raise ClientError(
                    ErrorKind.SERVER_ERROR, "The backend did not confirm every occurrence."
                )
        except (ClientError, ValueError) as exc:
            # Being offline is recoverable regardless of how often the patient checks.
            if isinstance(exc, ClientError) and exc.kind != ErrorKind.NETWORK_UNAVAILABLE:
                for op_id in ops:
                    db.mark_outbox_retry(op_id, exc.kind.value)
            continue
        for op_id in ops:
            db.mark_outbox_completed(op_id)
        synced += len(ops)
    return SyncBatchOutcome(len(event_ops), synced, len(event_ops) - synced)
