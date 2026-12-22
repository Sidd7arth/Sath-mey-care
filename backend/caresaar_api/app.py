"""FastAPI application factory for Caresaar backend."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from caresaar_api.config.settings import Settings, get_settings
from caresaar_api.controllers.caregiver_controller import CaregiverController
from caresaar_api.controllers.consultation_controller import ConsultationController
from caresaar_api.controllers.medication_controller import MedicationController
from caresaar_api.controllers.prescription_controller import PrescriptionController
from caresaar_api.controllers.reminder_controller import ReminderController
from caresaar_api.jobs.retention import run_audio_retention
from caresaar_api.middleware.error_handler import register_exception_handlers
from caresaar_api.middleware.request_context import RequestContextMiddleware
from caresaar_api.repositories.consultation_repo import BackendStateRepository
from caresaar_api.routes.account import router as account_router
from caresaar_api.routes.caregivers import router as caregivers_router
from caresaar_api.routes.consultations import router as consultations_router
from caresaar_api.routes.health import router as health_router
from caresaar_api.routes.medications import router as medications_router
from caresaar_api.routes.prescriptions import router as prescriptions_router
from caresaar_api.routes.reminders import router as reminders_router
from caresaar_api.services.extraction.extraction_service import ExtractionService
from caresaar_api.services.extraction.llm_adapter import (
    LanguageModelProvider,
    build_llm_provider,
)
from caresaar_api.services.medication.image_provider_adapter import (
    MedicationSearchProvider,
    build_medication_provider,
)
from caresaar_api.services.medication.medication_search_service import MedicationSearchService
from caresaar_api.services.notifications.escalation_service import EscalationService
from caresaar_api.services.notifications.whatsapp_adapter import (
    CaregiverNotificationProvider,
    WhatsAppCloudAdapter,
)
from caresaar_api.services.speech.google_tts_adapter import GoogleTtsAdapter, TextToSpeechProvider
from caresaar_api.services.speech.tts_service import TtsService
from caresaar_api.services.storage.audio_storage import PrivateAudioStorage
from caresaar_api.services.storage.supabase_sync import SupabaseCloudSyncAdapter
from caresaar_api.services.transcription.google_stt_adapter import (
    GoogleSttAdapter,
    SpeechToTextProvider,
)
from caresaar_api.services.transcription.transcription_service import TranscriptionService
from caresaar_api.utils.logging import configure_logging


def create_app(
    settings: Settings | None = None,
    repo: BackendStateRepository | None = None,
    audio_storage: PrivateAudioStorage | None = None,
    stt_provider: SpeechToTextProvider | None = None,
    llm_provider: LanguageModelProvider | None = None,
    medication_provider: MedicationSearchProvider | None = None,
    supabase_sync: SupabaseCloudSyncAdapter | None = None,
    tts_provider: TextToSpeechProvider | None = None,
    whatsapp_provider: CaregiverNotificationProvider | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    resolved_settings = settings or get_settings()
    configure_logging()
    resolved_repo = repo or BackendStateRepository(
        Path.cwd() / ".caresaar_data" / "backend_state.db"
    )
    resolved_storage = audio_storage or PrivateAudioStorage()
    resolved_supabase = supabase_sync or SupabaseCloudSyncAdapter(resolved_settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        retention = asyncio.create_task(run_audio_retention(resolved_repo, resolved_storage))
        mirror = asyncio.create_task(resolved_supabase.run(resolved_repo))
        try:
            yield
        finally:
            retention.cancel()
            mirror.cancel()
            await asyncio.gather(retention, mirror, return_exceptions=True)

    app = FastAPI(
        title="Caresaar Companion API",
        version="0.1.0",
        docs_url="/docs" if resolved_settings.app_env != "production" else None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.dependency_overrides[get_settings] = lambda: resolved_settings

    resolved_stt: SpeechToTextProvider = stt_provider or GoogleSttAdapter(resolved_settings)
    resolved_llm: LanguageModelProvider = llm_provider or build_llm_provider(resolved_settings)
    resolved_med: MedicationSearchProvider = (
        medication_provider or build_medication_provider(resolved_settings)
    )
    resolved_tts: TextToSpeechProvider = tts_provider or GoogleTtsAdapter(resolved_settings)
    resolved_wa: CaregiverNotificationProvider = (
        whatsapp_provider or WhatsAppCloudAdapter(resolved_settings)
    )
    escalation_service = EscalationService(repo=resolved_repo, provider=resolved_wa)

    app.state.repo = resolved_repo
    app.state.audio_storage = resolved_storage
    app.state.consultation_controller = ConsultationController(
        repo=resolved_repo,
        storage=resolved_storage,
        transcription_service=TranscriptionService(resolved_stt),
        settings=resolved_settings,
    )
    app.state.prescription_controller = PrescriptionController(
        repo=resolved_repo,
        extraction_service=ExtractionService(resolved_llm),
    )
    app.state.medication_controller = MedicationController(
        search_service=MedicationSearchService(resolved_med),
    )
    app.state.reminder_controller = ReminderController(
        repo=resolved_repo,
        tts_service=TtsService(resolved_tts),
        reminder_demo=(
            resolved_settings.app_env == "development"
            and resolved_settings.auth_mode == "dev_local"
        ),
        escalation_service=escalation_service,
    )
    app.state.caregiver_controller = CaregiverController(
        repo=resolved_repo,
        escalation_service=escalation_service,
        settings=resolved_settings,
    )

    app.add_middleware(RequestContextMiddleware)
    if resolved_settings.public_app_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(resolved_settings.public_app_origins),
            allow_credentials=False,
            allow_methods=["GET", "POST", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID", "X-Dev-User-Id"],
        )

    register_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(account_router)
    app.include_router(consultations_router)
    app.include_router(prescriptions_router)
    app.include_router(medications_router)
    app.include_router(reminders_router)
    app.include_router(caregivers_router)
    return app
