"""Sign in and cache the backend's patient profile in account-specific storage."""

from __future__ import annotations

import os
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from sqlite3 import Error as SQLiteError
from uuid import UUID

import httpx

from caresaar.core.error.errors import ClientError, ErrorKind
from caresaar.core.network.api_client import CaresaarApiClient, RemotePatient, RemoteSession
from caresaar.core.time.clock import DEFAULT_TIMEZONE
from caresaar.data.local.database import LocalDatabase
from caresaar.data.sync.outbox_sync import SyncBatchOutcome
from caresaar.domain.model.models import PatientProfile
from caresaar.feature.caregiver.presenter import format_honest_notification_status
from caresaar.feature.home.presenter import HomePresenter, HomeSummary
from caresaar.scheduling.worker.sync_worker import ReminderSyncWorker


def load_backend_origin(raw_url: str | None = None) -> str | None:
    """Read the public HTTPS origin supplied by the runtime or the Android build."""
    raw_url = raw_url or os.getenv("CARESAAR_API_BASE_URL")
    assets_dir = os.getenv("FLET_ASSETS_DIR")
    if not raw_url and assets_dir:
        try:
            raw_url = (Path(assets_dir) / "backend-url.txt").read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return None
    if not raw_url:
        return None
    try:
        url = httpx.URL(raw_url.strip())
    except httpx.InvalidURL:
        return None
    if (
        url.scheme == "https"
        and url.host
        and not url.userinfo
        and url.raw_path == b"/"
        and not url.fragment
    ):
        return str(url).rstrip("/")
    return None


class PatientSetupPresenter:
    """Manages the active session and profile for the signed-in account."""

    def __init__(self, api: CaresaarApiClient, app_data: Path) -> None:
        self._api = api
        backend_key = sha256(api.base_url.encode("utf-8")).hexdigest()
        self._account_root = app_data / "accounts" / backend_key
        self._user_id: UUID | None = None
        self._refresh_token: str | None = None

    @property
    def signed_in(self) -> bool:
        return self._user_id is not None

    @property
    def user_id(self) -> UUID | None:
        return self._user_id

    @property
    def refresh_token(self) -> str | None:
        return self._refresh_token

    @property
    def account_data_dir(self) -> Path | None:
        """App-private directory shared by this account's Android features."""
        if self._user_id is None:
            return None
        return self._account_root / str(self._user_id)

    def sign_in(self, email: str, password: str) -> HomeSummary | None:
        return self._open_session(self._api.sign_in(email.strip(), password))

    def sign_up(self, email: str, password: str) -> HomeSummary | None:
        session = self._api.sign_up(email.strip(), password)
        return self._open_session(session) if session is not None else None

    def restore_session(self, refresh_token: str) -> None:
        self._activate_session(self._api.refresh_session(refresh_token))

    def load_primary_profile(self) -> HomeSummary | None:
        if self._user_id is None:
            raise ClientError(ErrorKind.UNAUTHORIZED, "Sign in to load your profile.")
        patient = self._api.get_primary_patient()
        return self._save_profile(self._user_id, patient) if patient else None

    def _activate_session(self, session: RemoteSession) -> None:
        self._api.set_bearer_token(session.access_token)
        self._user_id = session.user_id
        self._refresh_token = session.refresh_token

    def _open_session(self, session: RemoteSession) -> HomeSummary | None:
        self._activate_session(session)
        try:
            return self.load_primary_profile()
        except ClientError:
            self.sign_out()
            raise

    def set_up_profile(self, display_name: str, language: str) -> HomeSummary:
        if self._user_id is None:
            raise ClientError(ErrorKind.UNAUTHORIZED, "Sign in to set up a profile.")
        remote_patient = self._api.set_up_primary_patient(
            display_name.strip(), language, DEFAULT_TIMEZONE
        )
        return self._save_profile(self._user_id, remote_patient)

    def sync_caregiver_alerts(self) -> str:
        if self._user_id is None:
            raise ClientError(ErrorKind.UNAUTHORIZED, "Sign in to check caregiver alerts.")
        path = self._account_root / str(self._user_id) / "caresaar_local.db"
        with closing(LocalDatabase(path)) as db:
            patient = db.get_primary_patient()
            if patient is None:
                return "Save a patient profile before checking caregiver alerts."
            worker = ReminderSyncWorker(db, self._api)
            worker.evaluate_overdue_events(patient.id)
            if worker.sync_pending().failed:
                return "Reminder sync unavailable. Check the connection and try again."
            attempts = self._api.list_notifications(patient.id)
            return (format_honest_notification_status(attempts[-1]) if attempts
                    else "No caregiver alert has been submitted.")

    def sync_pending_actions(self) -> SyncBatchOutcome:
        """Try to send saved actions when the signed-in app is open."""
        with closing(self.open_local_database()) as db:
            return ReminderSyncWorker(db, self._api).sync_pending()

    def sign_out(self) -> None:
        self._api.set_bearer_token(None)
        self._user_id = None
        self._refresh_token = None

    def open_local_database(self) -> LocalDatabase:
        if self._user_id is None:
            raise ClientError(ErrorKind.UNAUTHORIZED, "Sign in to open the patient profile.")
        return self._open_database(self._user_id)

    def load_cached_profile(self, user_id: UUID) -> tuple[Path, HomeSummary] | None:
        path = self._account_root / str(user_id) / "caresaar_local.db"
        if not path.is_file():
            return None
        with closing(LocalDatabase(path)) as db:
            summary = HomePresenter(db).load_summary()
        return (path, summary) if summary.patient is not None else None

    def _open_database(self, user_id: UUID) -> LocalDatabase:
        return LocalDatabase(self._account_root / str(user_id) / "caresaar_local.db")

    def _save_profile(self, user_id: UUID, remote_patient: RemotePatient) -> HomeSummary:
        if remote_patient.owner_user_id != str(user_id):
            raise ClientError(ErrorKind.SERVER_ERROR, "The profile account did not match.")
        try:
            profile = PatientProfile(
                id=str(UUID(remote_patient.id)),
                display_name=remote_patient.display_name,
                preferred_language=remote_patient.preferred_language,
                timezone=remote_patient.timezone,
            )
        except ValueError:
            raise ClientError(ErrorKind.SERVER_ERROR, "The profile response was invalid.") from None
        try:
            with closing(self._open_database(user_id)) as db:
                db.upsert_patient(profile)
                return HomePresenter(db).load_summary()
        except (OSError, SQLiteError):
            raise ClientError(ErrorKind.UNAVAILABLE, "Could not save the profile on this phone.") from None
