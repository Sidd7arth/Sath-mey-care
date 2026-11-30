"""Controller handling patient schedule retrieval and reminder event synchronization."""

from __future__ import annotations

import base64
import logging
from datetime import UTC
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status

from caresaar_api.middleware.auth import AuthenticatedActor
from caresaar_api.repositories.consultation_repo import (
    BackendStateRepository,
    ReminderEventRecord,
)
from caresaar_api.schemas.contracts import ReminderEventSyncRequest, ReminderStatus
from caresaar_api.schemas.prescriptions import ActiveScheduleSummary
from caresaar_api.schemas.reminders import (
    DemoApproval,
    DemoBinding,
    PatientScheduleResponse,
    ReminderEventSyncResponse,
    ReminderEventSyncResponseItem,
    ScheduleTtsRequest,
    ScheduleTtsResponse,
)
from caresaar_api.services.notifications.escalation_service import EscalationService
from caresaar_api.services.speech.tts_service import TtsService
from caresaar_api.services.storage.supabase_sync import SupabaseCloudSyncAdapter

logger = logging.getLogger("caresaar_api.reminders")


def _to_event_item(rec: ReminderEventRecord) -> ReminderEventSyncResponseItem:
    return ReminderEventSyncResponseItem(
        id=UUID(rec.id),
        patient_id=UUID(rec.patient_id),
        schedule_id=UUID(rec.schedule_id),
        scheduled_at_utc=rec.scheduled_at_utc,
        scheduled_local_time=rec.scheduled_local_time,
        status=rec.status,
        acknowledged_at=rec.acknowledged_at,
        snoozed_until=rec.snoozed_until,
        unconfirmed_at=rec.unconfirmed_at,
        escalation_status=rec.escalation_status,
        idempotency_key=rec.idempotency_key,
        updated_at=rec.updated_at,
    )


class ReminderController:
    """Coordinates idempotent local-to-cloud reminder state synchronization."""

    def __init__(
        self,
        repo: BackendStateRepository,
        supabase_sync: SupabaseCloudSyncAdapter | None = None,
        tts_service: TtsService | None = None,
        escalation_service: EscalationService | None = None,
        reminder_demo: bool = False,
    ) -> None:
        self._reminder_demo = reminder_demo
        self._repo = repo
        self._supabase = supabase_sync
        self._tts = tts_service
        self._escalation = escalation_service

    def bind_demo_approval(self, body: DemoApproval, actor: AuthenticatedActor) -> DemoBinding:
        namespace = uuid5(body.occurrence_id, body.approved_at.astimezone(UTC).isoformat())
        if (
            not self._reminder_demo
            or actor.auth_mode != "dev_local"
            or actor.user_id != f"reminder-demo-{namespace}"
        ):
            raise HTTPException(403, "The DEMO requires a development backend with local auth.")
        local = body.scheduled_at.astimezone(ZoneInfo("Asia/Kolkata"))
        key = f"reminder-demo-schedule:{local:%Y-%m-%dT%H:%M}:v1"
        if (
            body.occurrence_id != uuid5(NAMESPACE_URL, f"caresaar:reminder:{key}")
            or local.second
            or local.microsecond
            or body.approved_at >= body.scheduled_at
        ):
            raise HTTPException(422, "Invalid approved DEMO occurrence.")
        return self._repo.bind_demo_approval(namespace, local, body.approved_at, actor.user_id)

    def get_patient_schedule(
        self,
        patient_id: str,
        actor: AuthenticatedActor,
    ) -> PatientScheduleResponse:
        schedules = self._repo.list_active_schedules_for_patient(patient_id, actor.user_id)
        return PatientScheduleResponse(
            patient_id=UUID(patient_id),
            schedules=[
                ActiveScheduleSummary(
                    id=UUID(s.id),
                    medication_id=UUID(s.medication_id),
                    name=s.name,
                    strength=s.strength,
                    formulation=s.formulation,
                    dose_instruction=s.dose_instruction,
                    frequency=s.frequency,
                    local_times=list(s.local_times),
                    food_instruction=s.food_instruction,
                    timezone=s.timezone,
                    is_active=s.is_active,
                    schedule_version=s.schedule_version,
                    confirmed_at=s.confirmed_at,
                )
                for s in schedules
            ],
        )

    async def sync_reminder_events(
        self,
        body: ReminderEventSyncRequest,
        actor: AuthenticatedActor,
    ) -> ReminderEventSyncResponse:
        records = self._repo.sync_reminder_events(body.events, actor.user_id)
        synthetic = self._reminder_demo and actor.auth_mode == "dev_local" and actor.user_id.startswith("reminder-demo-")
        if not synthetic and self._supabase is not None and self._supabase.is_configured():
            await self._supabase.upsert_rows(
                "reminder_events",
                [
                    {
                        "id": r.id,
                        "patient_id": r.patient_id,
                        "schedule_id": r.schedule_id,
                        "scheduled_at_utc": r.scheduled_at_utc.isoformat(),
                        "scheduled_local_time": r.scheduled_local_time,
                        "status": r.status.value,
                        "acknowledged_at": r.acknowledged_at.isoformat() if r.acknowledged_at else None,
                        "snoozed_until": r.snoozed_until.isoformat() if r.snoozed_until else None,
                        "unconfirmed_at": r.unconfirmed_at.isoformat() if r.unconfirmed_at else None,
                        "escalation_status": r.escalation_status.value,
                        "idempotency_key": r.idempotency_key,
                    }
                    for r in records
                ],
                on_conflict="idempotency_key",
            )
        if self._escalation is not None:
            for r in records:
                if r.status == ReminderStatus.UNCONFIRMED:
                    await self._escalation.process_unconfirmed_event(r.id)
            records = [self._repo.get_reminder_event_by_id(r.id) for r in records]

        logger.info("Synchronized reminder events", extra={"count": len(records)})
        return ReminderEventSyncResponse(
            synced_count=len(records),
            events=[_to_event_item(r) for r in records],
        )

    def list_patient_events(
        self,
        patient_id: str,
        actor: AuthenticatedActor,
    ) -> ReminderEventSyncResponse:
        records = self._repo.list_reminder_events_for_patient(patient_id, actor.user_id)
        return ReminderEventSyncResponse(
            synced_count=len(records),
            events=[_to_event_item(r) for r in records],
        )

    async def synthesize_schedule_tts(
        self,
        schedule_id: str,
        body: ScheduleTtsRequest,
        actor: AuthenticatedActor,
    ) -> ScheduleTtsResponse:
        if self._tts is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Text-to-Speech service is not initialized.",
            )
        # The opt-in phone fixture has a legacy non-UUID SQLite ID. Its wire UUID
        # names only this fixed synthetic phrase on a development backend.
        if (
            self._reminder_demo
            and schedule_id == "2e2a6e67-67bb-48cd-972f-11c11d7b6fb2"
            and actor.auth_mode == "dev_local"
            and actor.user_id == "reminder-demo"
        ):
            version = 1
            synthesized = await self._tts.synthesize_for_schedule(
                patient_name="DEMO",
                medicine_name="DEMO Medicine",
                dose_instruction="Practice reminder only. No medicine is needed.",
                strength=None,
                formulation=None,
                food_instruction=None,
                local_time=body.local_time,
                language=body.language,
                schedule_version=version,
            )
        else:
            sched = self._repo.get_schedule_for_actor(schedule_id, actor.user_id)
            patient = self._repo.assert_patient_access(sched.patient_id, actor.user_id)
            if not sched.is_active or body.local_time not in sched.local_times:
                raise HTTPException(409, "The approved schedule or time has changed.")
            version = sched.schedule_version
            synthesized = await self._tts.synthesize_for_schedule(
                patient_name=patient.display_name,
                medicine_name=sched.name,
                strength=sched.strength,
                formulation=sched.formulation,
                dose_instruction=sched.dose_instruction,
                food_instruction=sched.food_instruction,
                local_time=body.local_time,
                language=body.language,
                schedule_version=version,
            )
        asset = synthesized.asset
        audio_b64 = (
            base64.b64encode(asset.audio_bytes).decode("ascii")
            if asset.available and asset.audio_bytes
            else None
        )
        return ScheduleTtsResponse(
            schedule_id=UUID(schedule_id),
            schedule_version=version,
            local_time=body.local_time,
            phrase_hash=synthesized.phrase_hash,
            announcement_text=synthesized.announcement_text,
            language_code=asset.language_code,
            voice_name=asset.voice_name,
            audio_encoding=asset.audio_encoding,
            audio_base64=audio_b64,
            available=asset.available,
            error_code=asset.error_code,
            error_message=asset.error_message,
        )
