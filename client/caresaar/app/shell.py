"""Accessible Foundation UI shell (Tkinter) backed by local SQLite and backend health checks."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

if TYPE_CHECKING:
    import tkinter as tk
    from tkinter import filedialog, ttk
else:
    try:
        import tkinter as tk
        from tkinter import filedialog, ttk
    except ImportError:  # pragma: no cover - headless environments without python3-tk
        tk = None
        filedialog = None
        ttk = None

from caresaar.app.config import ClientConfig, load_client_config
from caresaar.audio.playback.player import OfflineReminderAudioManager
from caresaar.audio.recording.recorder import ForegroundAudioRecorder
from caresaar.audio.upload.uploader import ConsultationUploadCoordinator
from caresaar.core.error.errors import ClientError
from caresaar.core.network.api_client import CaresaarApiClient
from caresaar.core.permissions.permissions import PermissionKind, explain_permission_requirement
from caresaar.core.ui.strings import get_strings
from caresaar.core.ui.theme import DEFAULT_THEME
from caresaar.data.local.database import LocalDatabase
from caresaar.domain.model.models import CaregiverContact, PatientProfile
from caresaar.feature.caregiver.presenter import (
    CaregiverPresenter,
    format_honest_notification_status,
)
from caresaar.feature.medicines.presenter import MedicinesPresenter
from caresaar.feature.prescriptionreview.presenter import (
    CandidateDecision,
    EditableMedicationCandidate,
    PrescriptionReviewPresenter,
)
from caresaar.feature.recording.presenter import RecordingPresenter
from caresaar.feature.reminders.presenter import ReminderExperiencePresenter
from caresaar.feature.transcript.presenter import TranscriptPresenter
from caresaar.navigation.routes import ORDERED_ROUTES, Route, Router


@dataclass
class FoundationAppController:
    """UI-agnostic presenter coordinating all eight Caresaar screens."""

    db: LocalDatabase
    api: CaresaarApiClient
    router: Router
    language: str = "en"
    recording_dir: Path = field(default_factory=lambda: Path.home() / ".caresaar" / "recordings")
    tts_cache_dir: Path = field(default_factory=lambda: Path.home() / ".caresaar" / "tts_cache")
    recording_presenter: RecordingPresenter | None = None
    transcript_presenter: TranscriptPresenter | None = None
    review_presenter: PrescriptionReviewPresenter | None = None
    medicines_presenter: MedicinesPresenter | None = None
    reminder_presenter: ReminderExperiencePresenter | None = None
    caregiver_presenter: CaregiverPresenter | None = None

    def __post_init__(self) -> None:
        if self.recording_presenter is None:
            recorder = ForegroundAudioRecorder(self.recording_dir)
            uploader = ConsultationUploadCoordinator(self.api)
            self.recording_presenter = RecordingPresenter(recorder, uploader)
        if self.transcript_presenter is None:
            self.transcript_presenter = TranscriptPresenter(self.api)
        if self.review_presenter is None:
            self.review_presenter = PrescriptionReviewPresenter(self.api, self.db)
        if self.medicines_presenter is None:
            self.medicines_presenter = MedicinesPresenter(self.api)
        if self.reminder_presenter is None:
            audio_mgr = OfflineReminderAudioManager(self.db, self.tts_cache_dir)
            self.reminder_presenter = ReminderExperiencePresenter(self.db, audio_mgr)
        if self.caregiver_presenter is None:
            self.caregiver_presenter = CaregiverPresenter(self.db, self.api)

    def save_profile_and_caregiver(
        self,
        patient_name: str,
        preferred_language: str,
        caregiver_name: str,
        caregiver_phone_e164: str,
    ) -> PatientProfile:
        existing = self.db.get_primary_patient()
        patient_id = existing.id if existing else str(uuid4())
        patient = PatientProfile(
            id=patient_id,
            display_name=patient_name,
            preferred_language=preferred_language,
        )
        self.db.upsert_patient(patient)
        existing_cg = self.db.get_primary_caregiver(patient_id)
        caregiver = CaregiverContact(
            id=existing_cg.id if existing_cg else str(uuid4()),
            patient_id=patient_id,
            display_name=caregiver_name,
            phone_e164=caregiver_phone_e164,
            is_primary=True,
        )
        self.db.upsert_caregiver(caregiver)
        self.language = preferred_language
        return patient

    def check_backend_health(self) -> tuple[bool, str]:
        try:
            health = self.api.health_check()
            return True, f"Backend {health.status} ({health.environment}, auth={health.auth_mode})"
        except ClientError as exc:
            return False, exc.message


class CaresaarDesktopShell:
    """Elderly-accessible Foundation shell runnable via `python -m caresaar.app.shell`."""

    def __init__(self, controller: FoundationAppController) -> None:
        if tk is None:
            raise RuntimeError("Tkinter (_tkinter) is required to run CaresaarDesktopShell.")
        self.controller = controller
        self.root = tk.Tk()
        self.root.geometry("920x620")
        self.root.configure(bg=DEFAULT_THEME.bg_primary)
        self._build_layout()
        self._render()

    def _build_layout(self) -> None:
        self.header = tk.Frame(self.root, bg=DEFAULT_THEME.accent, padx=16, pady=12)
        self.header.pack(fill=tk.X)

        self.title_label = tk.Label(
            self.header,
            bg=DEFAULT_THEME.accent,
            fg=DEFAULT_THEME.accent_fg,
            font=(DEFAULT_THEME.font_family, DEFAULT_THEME.font_size_title, "bold"),
        )
        self.title_label.pack(side=tk.LEFT)

        self.lang_btn = tk.Button(
            self.header,
            text="EN / हिं",
            command=self._toggle_language,
            font=(DEFAULT_THEME.font_family, DEFAULT_THEME.font_size_button, "bold"),
            padx=14,
            pady=6,
        )
        self.lang_btn.pack(side=tk.RIGHT)

        body = tk.Frame(self.root, bg=DEFAULT_THEME.bg_primary)
        body.pack(fill=tk.BOTH, expand=True)

        self.sidebar = tk.Frame(body, bg=DEFAULT_THEME.bg_sidebar, width=240, padx=10, pady=12)
        self.sidebar.pack(side=tk.LEFT, fill=tk.Y)
        self.sidebar.pack_propagate(False)

        self.content = tk.Frame(body, bg=DEFAULT_THEME.bg_primary, padx=24, pady=20)
        self.content.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.status_bar = tk.Label(
            self.root,
            anchor="w",
            bg=DEFAULT_THEME.bg_sidebar,
            fg=DEFAULT_THEME.fg_muted,
            font=(DEFAULT_THEME.font_family, 12),
            padx=16,
            pady=8,
        )
        self.status_bar.pack(fill=tk.X, side=tk.BOTTOM)

    def _toggle_language(self) -> None:
        self.controller.language = "hi" if self.controller.language == "en" else "en"
        self._render()

    def _navigate(self, route: Route) -> None:
        self.controller.router.navigate(route)
        self._render()

    def _render(self) -> None:
        strings = get_strings(self.controller.language)
        self.root.title(strings["app_title"])
        self.title_label.config(text=strings["app_title"])
        self.status_bar.config(text=strings["safety_disclaimer"])

        for child in self.sidebar.winfo_children():
            child.destroy()

        route_titles = {
            Route.ONBOARDING: strings["nav_onboarding"],
            Route.HOME: strings["nav_home"],
            Route.RECORDING: strings["nav_recording"],
            Route.TRANSCRIPT: strings["nav_transcript"],
            Route.PRESCRIPTION_REVIEW: strings["nav_prescription_review"],
            Route.MEDICINES: strings["nav_medicines"],
            Route.REMINDER: strings["nav_reminder"],
            Route.CAREGIVER: strings["nav_caregiver"],
        }

        for route in ORDERED_ROUTES:
            is_active = route == self.controller.router.current
            btn = tk.Button(
                self.sidebar,
                text=route_titles[route],
                anchor="w",
                command=partial(self._navigate, route),
                bg=DEFAULT_THEME.accent if is_active else DEFAULT_THEME.bg_card,
                fg=DEFAULT_THEME.accent_fg if is_active else DEFAULT_THEME.fg_primary,
                font=(DEFAULT_THEME.font_family, DEFAULT_THEME.font_size_body, "bold" if is_active else "normal"),
                padx=12,
                pady=10,
                relief=tk.FLAT,
            )
            btn.pack(fill=tk.X, pady=4)

        for child in self.content.winfo_children():
            child.destroy()

        current = self.controller.router.current
        tk.Label(
            self.content,
            text=route_titles[current],
            bg=DEFAULT_THEME.bg_primary,
            fg=DEFAULT_THEME.fg_primary,
            font=(DEFAULT_THEME.font_family, DEFAULT_THEME.font_size_title, "bold"),
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 14))

        if current == Route.ONBOARDING:
            self._render_onboarding(strings)
        elif current == Route.HOME:
            self._render_home(strings)
        elif current == Route.RECORDING:
            self._render_recording(strings)
        elif current == Route.TRANSCRIPT:
            self._render_transcript(strings)
        elif current == Route.PRESCRIPTION_REVIEW:
            self._render_prescription_review(strings)
        elif current == Route.MEDICINES:
            self._render_medicines(strings)
        elif current == Route.REMINDER:
            self._render_reminder(strings)
        elif current == Route.CAREGIVER:
            self._render_caregiver(strings)
        else:
            self._render_phase_placeholder(current, strings)

    def _render_home(self, strings: dict[str, str]) -> None:
        patient = self.controller.db.get_primary_patient()
        card = tk.Frame(self.content, bg=DEFAULT_THEME.bg_card, padx=18, pady=18, relief=tk.GROOVE, bd=1)
        card.pack(fill=tk.X, pady=(0, 14))

        summary = (
            f"{strings['patient_name_label']}: {patient.display_name} ({patient.timezone})"
            if patient
            else "No patient profile saved yet. Open Profile & Caregiver to begin."
        )
        tk.Label(
            card,
            text=summary,
            bg=DEFAULT_THEME.bg_card,
            fg=DEFAULT_THEME.fg_primary,
            font=(DEFAULT_THEME.font_family, DEFAULT_THEME.font_size_heading),
            anchor="w",
            wraplength=560,
            justify=tk.LEFT,
        ).pack(fill=tk.X, pady=(0, 12))

        status_var = tk.StringVar(value="")

        def probe_backend() -> None:
            _ok, msg = self.controller.check_backend_health()
            status_var.set(msg)

        tk.Button(
            card,
            text=strings["backend_check"],
            command=probe_backend,
            bg=DEFAULT_THEME.accent,
            fg=DEFAULT_THEME.accent_fg,
            font=(DEFAULT_THEME.font_family, DEFAULT_THEME.font_size_button, "bold"),
            padx=16,
            pady=10,
        ).pack(anchor="w")

        tk.Label(
            card,
            textvariable=status_var,
            bg=DEFAULT_THEME.bg_card,
            fg=DEFAULT_THEME.fg_muted,
            font=(DEFAULT_THEME.font_family, 13),
            anchor="w",
            wraplength=560,
        ).pack(fill=tk.X, pady=(10, 0))

    def _render_onboarding(self, strings: dict[str, str]) -> None:
        patient = self.controller.db.get_primary_patient()
        caregiver = self.controller.db.get_primary_caregiver(patient.id) if patient else None

        card = tk.Frame(self.content, bg=DEFAULT_THEME.bg_card, padx=18, pady=18, relief=tk.GROOVE, bd=1)
        card.pack(fill=tk.X)

        p_name = tk.StringVar(value=patient.display_name if patient else "")
        c_name = tk.StringVar(value=caregiver.display_name if caregiver else "")
        c_phone = tk.StringVar(value=caregiver.phone_e164 if caregiver else "+91")
        lang_var = tk.StringVar(value=patient.preferred_language if patient else self.controller.language)
        feedback_var = tk.StringVar(value="")

        for label_text, var in (
            (strings["patient_name_label"], p_name),
            (strings["caregiver_name_label"], c_name),
            (strings["caregiver_phone_label"], c_phone),
        ):
            tk.Label(
                card,
                text=label_text,
                bg=DEFAULT_THEME.bg_card,
                fg=DEFAULT_THEME.fg_primary,
                font=(DEFAULT_THEME.font_family, DEFAULT_THEME.font_size_body, "bold"),
                anchor="w",
            ).pack(fill=tk.X, pady=(6, 2))
            ttk.Entry(card, textvariable=var, font=(DEFAULT_THEME.font_family, 14)).pack(fill=tk.X)

        tk.Label(
            card,
            text=strings["caregiver_notice"],
            bg=DEFAULT_THEME.warning_bg,
            fg=DEFAULT_THEME.warning_fg,
            font=(DEFAULT_THEME.font_family, 12),
            wraplength=560,
            justify=tk.LEFT,
            padx=10,
            pady=8,
        ).pack(fill=tk.X, pady=12)

        def on_save() -> None:
            try:
                self.controller.save_profile_and_caregiver(
                    p_name.get(),
                    lang_var.get(),
                    c_name.get(),
                    c_phone.get(),
                )
                feedback_var.set(strings["profile_saved"])
                self._render()
            except ValueError as exc:
                feedback_var.set(str(exc))

        tk.Button(
            card,
            text=strings["save_profile"],
            command=on_save,
            bg=DEFAULT_THEME.accent,
            fg=DEFAULT_THEME.accent_fg,
            font=(DEFAULT_THEME.font_family, DEFAULT_THEME.font_size_button, "bold"),
            padx=16,
            pady=10,
        ).pack(anchor="w")

        tk.Label(
            card,
            textvariable=feedback_var,
            bg=DEFAULT_THEME.bg_card,
            fg=DEFAULT_THEME.fg_muted,
            font=(DEFAULT_THEME.font_family, 13),
        ).pack(anchor="w", pady=(8, 0))

    def _render_recording(self, strings: dict[str, str]) -> None:
        assert self.controller.recording_presenter is not None
        assert self.controller.transcript_presenter is not None
        rec_presenter = self.controller.recording_presenter
        tr_presenter = self.controller.transcript_presenter

        card = tk.Frame(self.content, bg=DEFAULT_THEME.bg_card, padx=18, pady=18, relief=tk.GROOVE, bd=1)
        card.pack(fill=tk.X)

        tk.Label(
            card,
            text=strings["consent_banner"],
            bg=DEFAULT_THEME.warning_bg,
            fg=DEFAULT_THEME.warning_fg,
            font=(DEFAULT_THEME.font_family, 12),
            wraplength=560,
            justify=tk.LEFT,
            padx=10,
            pady=8,
        ).pack(fill=tk.X, pady=(0, 10))

        consent_var = tk.BooleanVar(value=rec_presenter.state.consent_confirmed)
        ttk.Checkbutton(
            card,
            text="Participant consent obtained",
            variable=consent_var,
        ).pack(anchor="w", pady=(0, 8))

        status_var = tk.StringVar(
            value=rec_presenter.state.error_message
            or f"State: {rec_presenter.state.recorder_state.value}"
        )

        def pick_and_submit() -> None:
            rec_presenter.state.consent_confirmed = consent_var.get()
            if not rec_presenter.state.consent_confirmed:
                status_var.set("Confirm participant consent before uploading.")
                return
            patient = self.controller.db.get_primary_patient()
            if patient is None:
                status_var.set("Save a patient profile first.")
                return
            chosen = filedialog.askopenfilename(
                title="Select WAV/FLAC/MP3 Consultation Recording",
                filetypes=[("Audio files", "*.wav *.flac *.mp3 *.ogg *.webm")],
            )
            if not chosen:
                return
            transcript = rec_presenter.submit_recording(
                patient_id=patient.id,
                language_hint="hi-IN" if patient.preferred_language == "hi" else "en-IN",
                audio_path_override=Path(chosen),
            )
            if transcript is not None:
                tr_presenter.apply_remote_transcript(transcript)
                self._navigate(Route.TRANSCRIPT)
            else:
                status_var.set(rec_presenter.state.error_message or "Upload failed.")

        tk.Button(
            card,
            text=strings["submit_recording"],
            command=pick_and_submit,
            bg=DEFAULT_THEME.accent,
            fg=DEFAULT_THEME.accent_fg,
            font=(DEFAULT_THEME.font_family, DEFAULT_THEME.font_size_button, "bold"),
            padx=16,
            pady=10,
        ).pack(anchor="w")

        tk.Label(
            card,
            textvariable=status_var,
            bg=DEFAULT_THEME.bg_card,
            fg=DEFAULT_THEME.fg_muted,
            font=(DEFAULT_THEME.font_family, 13),
            wraplength=560,
        ).pack(fill=tk.X, pady=(10, 0))

    def _render_transcript(self, strings: dict[str, str]) -> None:
        assert self.controller.transcript_presenter is not None
        st = self.controller.transcript_presenter.state
        card = tk.Frame(self.content, bg=DEFAULT_THEME.bg_card, padx=18, pady=18, relief=tk.GROOVE, bd=1)
        card.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            card,
            text=f"Status: {st.status.value}  |  Language: {st.detected_language or '-'}",
            bg=DEFAULT_THEME.bg_card,
            fg=DEFAULT_THEME.fg_muted,
            font=(DEFAULT_THEME.font_family, 13, "bold"),
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 8))

        text_box = tk.Text(card, height=8, font=(DEFAULT_THEME.font_family, 14), wrap=tk.WORD)
        text_box.insert("1.0", st.transcript_text)
        text_box.pack(fill=tk.BOTH, expand=True, pady=(0, 10))

        feedback_var = tk.StringVar(value=st.error_message or "")

        def save_edits() -> None:
            assert self.controller.transcript_presenter is not None
            if not st.consultation_id:
                feedback_var.set("No active consultation transcript loaded.")
                return
            updated = self.controller.transcript_presenter.save_edited_transcript(
                st.consultation_id,
                text_box.get("1.0", tk.END),
            )
            feedback_var.set(updated.error_message or "Transcript saved.")

        tk.Button(
            card,
            text=strings["save_transcript"],
            command=save_edits,
            bg=DEFAULT_THEME.accent,
            fg=DEFAULT_THEME.accent_fg,
            font=(DEFAULT_THEME.font_family, DEFAULT_THEME.font_size_button, "bold"),
            padx=16,
            pady=10,
        ).pack(anchor="w")

        tk.Label(
            card,
            textvariable=feedback_var,
            bg=DEFAULT_THEME.bg_card,
            fg=DEFAULT_THEME.fg_muted,
            font=(DEFAULT_THEME.font_family, 13),
        ).pack(anchor="w", pady=(8, 0))

    def _render_prescription_review(self, _strings: dict[str, str]) -> None:
        assert self.controller.review_presenter is not None
        rev = self.controller.review_presenter
        card = tk.Frame(self.content, bg=DEFAULT_THEME.bg_card, padx=18, pady=18, relief=tk.GROOVE, bd=1)
        card.pack(fill=tk.BOTH, expand=True)

        if not rev.state.candidates:
            tk.Label(
                card,
                text="No extracted prescription candidates loaded yet. Run extraction from Transcript.",
                bg=DEFAULT_THEME.bg_card,
                fg=DEFAULT_THEME.fg_muted,
                font=(DEFAULT_THEME.font_family, 14),
                wraplength=560,
                justify=tk.LEFT,
            ).pack(anchor="w")
            return

        collect_edits: list[Callable[[], None]] = []

        def candidate_editor(cand: EditableMedicationCandidate) -> None:
            summary = f"{cand.name} ({cand.strength or 'strength ?'}, {cand.formulation or 'form ?'})"
            quote = " | ".join(cand.source_quotes) or "No source quotation"
            tk.Label(
                card,
                text=f"{summary}\nQuote: {quote}\nMissing: {', '.join(cand.missing_fields) or 'none'}",
                bg=DEFAULT_THEME.warning_bg if cand.needs_review else DEFAULT_THEME.bg_primary,
                fg=DEFAULT_THEME.fg_primary,
                font=(DEFAULT_THEME.font_family, 13),
                justify=tk.LEFT,
                anchor="w",
                padx=10,
                pady=8,
            ).pack(fill=tk.X, pady=4)
            fields = tk.Frame(card, bg=DEFAULT_THEME.bg_card)
            fields.pack(fill=tk.X)
            entries: dict[str, tk.StringVar] = {}
            for row, (key, label, value) in enumerate((
                ("name", "Medicine", cand.name),
                ("strength", "Strength", cand.strength),
                ("formulation", "Form", cand.formulation),
                ("dose", "Dose", cand.dose_instruction),
                ("frequency", "Frequency (e.g. once_daily)", cand.frequency),
                ("times", "Times (HH:MM, comma-separated)", ", ".join(cand.local_times)),
                ("food", "Food (e.g. after_food or any)", cand.food_instruction),
                ("start", "Start date (YYYY-MM-DD)", cand.start_date),
                ("end", "Last day (YYYY-MM-DD)", cand.end_date),
            )):
                entry = tk.StringVar(value=value or "")
                entries[key] = entry
                tk.Label(fields, text=label).grid(row=row, column=0, sticky="w")
                tk.Entry(fields, textvariable=entry).grid(row=row, column=1, sticky="ew")
            fields.columnconfigure(1, weight=1)
            decision = tk.StringVar(value=cand.decision.value)

            def collect() -> None:
                values = {key: entry.get().strip() for key, entry in entries.items()}
                rev.edit_candidate(
                    cand.id,
                    name=values["name"], strength=values["strength"], formulation=values["formulation"],
                    dose_instruction=values["dose"], frequency=values["frequency"],
                    local_times=[t.strip() for t in values["times"].split(",")] if values["times"] else [],
                    food_instruction=values["food"], start_date=values["start"], end_date=values["end"],
                    decision=CandidateDecision(decision.get()),
                )

            collect_edits.append(collect)
            for value in (CandidateDecision.ACCEPTED, CandidateDecision.REJECTED):
                tk.Radiobutton(card, text=value.value.title(), variable=decision, value=value.value).pack(
                    anchor="w"
                )

        for cand in rev.state.candidates:
            candidate_editor(cand)

        feedback = tk.StringVar(value=rev.state.error_message or "")

        def confirm() -> None:
            for collect in collect_edits:
                collect()
            patient = self.controller.db.get_primary_patient()
            res = rev.confirm_and_activate(
                confirmed_by=patient.display_name if patient else "Caregiver",
                timezone_name=patient.timezone if patient else "Asia/Kolkata",
            )
            feedback.set("Approved schedule saved on this device." if res else (rev.state.error_message or "Blocked"))

        tk.Button(
            card,
            text="Confirm & Activate Schedule",
            command=confirm,
            bg=DEFAULT_THEME.accent,
            fg=DEFAULT_THEME.accent_fg,
            font=(DEFAULT_THEME.font_family, DEFAULT_THEME.font_size_button, "bold"),
            padx=14,
            pady=8,
        ).pack(anchor="w", pady=(8, 4))
        tk.Label(card, textvariable=feedback, bg=DEFAULT_THEME.bg_card, fg=DEFAULT_THEME.fg_muted).pack(
            anchor="w"
        )

    def _render_medicines(self, _strings: dict[str, str]) -> None:
        patient = self.controller.db.get_primary_patient()
        schedules = self.controller.db.list_active_schedules(patient.id) if patient else []
        card = tk.Frame(self.content, bg=DEFAULT_THEME.bg_card, padx=18, pady=18, relief=tk.GROOVE, bd=1)
        card.pack(fill=tk.X)
        if not schedules:
            tk.Label(
                card,
                text="No confirmed active schedules stored locally yet.",
                bg=DEFAULT_THEME.bg_card,
                fg=DEFAULT_THEME.fg_muted,
                font=(DEFAULT_THEME.font_family, 14),
            ).pack(anchor="w")
            return
        for s in schedules:
            tk.Label(
                card,
                text=f"Schedule {s.id[:8]} · {s.frequency} at {', '.join(s.local_times)} ({s.timezone})",
                bg=DEFAULT_THEME.bg_card,
                fg=DEFAULT_THEME.fg_primary,
                font=(DEFAULT_THEME.font_family, 14),
            ).pack(anchor="w", pady=4)

    def _render_reminder(self, strings: dict[str, str]) -> None:
        assert self.controller.reminder_presenter is not None
        patient = self.controller.db.get_primary_patient()
        upcoming = self.controller.db.list_upcoming_events(patient.id) if patient else []
        card = tk.Frame(self.content, bg=DEFAULT_THEME.bg_card, padx=18, pady=18, relief=tk.GROOVE, bd=1)
        card.pack(fill=tk.X)
        if not upcoming:
            tk.Label(
                card,
                text="No upcoming reminders due locally.",
                bg=DEFAULT_THEME.bg_card,
                fg=DEFAULT_THEME.fg_muted,
                font=(DEFAULT_THEME.font_family, 14),
            ).pack(anchor="w")
            return
        evt = upcoming[0]
        due = self.controller.reminder_presenter.open_due_reminder(
            evt.id,
            language=self.controller.language,
            autoplay=False,
        )
        if due is None:
            return
        tk.Label(
            card,
            text=f"{due.medicine_name} ({due.strength_and_form})\n{due.scheduled_time_label} · {due.instruction_text}",
            bg=DEFAULT_THEME.bg_card,
            fg=DEFAULT_THEME.fg_primary,
            font=(DEFAULT_THEME.font_family, DEFAULT_THEME.font_size_heading, "bold"),
            justify=tk.LEFT,
        ).pack(anchor="w", pady=(0, 12))
        def on_taken() -> None:
            assert self.controller.reminder_presenter is not None
            self.controller.reminder_presenter.mark_medicine_taken(due.event_id)
            self._render()

        def on_snooze() -> None:
            assert self.controller.reminder_presenter is not None
            self.controller.reminder_presenter.snooze(due.event_id)
            self._render()

        tk.Button(
            card,
            text=strings["medicine_taken"],
            command=on_taken,
            bg=DEFAULT_THEME.success_bg,
            fg=DEFAULT_THEME.success_fg,
            font=(DEFAULT_THEME.font_family, DEFAULT_THEME.font_size_button, "bold"),
            padx=16,
            pady=10,
        ).pack(side=tk.LEFT, padx=(0, 10))
        tk.Button(
            card,
            text=strings["snooze"],
            command=on_snooze,
            font=(DEFAULT_THEME.font_family, DEFAULT_THEME.font_size_button),
            padx=14,
            pady=10,
        ).pack(side=tk.LEFT)

    def _render_caregiver(self, strings: dict[str, str]) -> None:
        assert self.controller.caregiver_presenter is not None
        patient = self.controller.db.get_primary_patient()
        cg = self.controller.db.get_primary_caregiver(patient.id) if patient else None
        card = tk.Frame(self.content, bg=DEFAULT_THEME.bg_card, padx=18, pady=18, relief=tk.GROOVE, bd=1)
        card.pack(fill=tk.X)
        text = (
            f"{cg.display_name} ({cg.phone_e164})\n{strings['caregiver_notice']}"
            if cg
            else "No primary caregiver configured. Use Profile & Caregiver to register."
        )
        tk.Label(
            card,
            text=text,
            bg=DEFAULT_THEME.bg_card,
            fg=DEFAULT_THEME.fg_primary,
            font=(DEFAULT_THEME.font_family, 14),
            wraplength=560,
            justify=tk.LEFT,
        ).pack(anchor="w")
        for att in self.controller.caregiver_presenter.state.attempts:
            tk.Label(
                card,
                text=format_honest_notification_status(att),
                bg=DEFAULT_THEME.bg_card,
                fg=DEFAULT_THEME.fg_muted,
                font=(DEFAULT_THEME.font_family, 12),
            ).pack(anchor="w", pady=2)

    def _render_phase_placeholder(self, route: Route, strings: dict[str, str]) -> None:
        explanation = (
            explain_permission_requirement(PermissionKind.MICROPHONE, self.controller.language)
            if route == Route.RECORDING
            else explain_permission_requirement(PermissionKind.NOTIFICATIONS, self.controller.language)
        )
        card = tk.Frame(self.content, bg=DEFAULT_THEME.bg_card, padx=18, pady=18, relief=tk.GROOVE, bd=1)
        card.pack(fill=tk.X)
        tk.Label(
            card,
            text=f"Foundation Shell Ready — Route '{route.value}' scheduled for feature phase.",
            bg=DEFAULT_THEME.bg_card,
            fg=DEFAULT_THEME.fg_primary,
            font=(DEFAULT_THEME.font_family, DEFAULT_THEME.font_size_body, "bold"),
            wraplength=560,
            justify=tk.LEFT,
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 10))
        tk.Label(
            card,
            text=explanation,
            bg=DEFAULT_THEME.bg_card,
            fg=DEFAULT_THEME.fg_muted,
            font=(DEFAULT_THEME.font_family, 13),
            wraplength=560,
            justify=tk.LEFT,
            anchor="w",
        ).pack(fill=tk.X)

    def run(self) -> None:
        self.root.mainloop()


def create_foundation_controller(config: ClientConfig | None = None) -> FoundationAppController:
    resolved = config or load_client_config()
    db = LocalDatabase(resolved.local_db_path)
    api = CaresaarApiClient(base_url=resolved.backend_base_url)
    return FoundationAppController(
        db=db,
        api=api,
        router=Router(current=Route.HOME),
        language=resolved.default_language,
    )


def main() -> None:
    controller = create_foundation_controller()
    try:
        shell = CaresaarDesktopShell(controller)
        shell.run()
    finally:
        controller.db.close()


if __name__ == "__main__":
    main()
