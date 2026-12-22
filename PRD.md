# PRD.md — AI Elderly Care Companion

**Document status:** Hackathon MVP specification  
**Primary platform:** Android  
**Initial market:** India  
**Initial languages:** Hindi and English  
**Version:** 1.0

## 1. Product summary

The AI Elderly Care Companion helps elderly people follow doctor-provided instructions with less dependence on memory and manual data entry. A patient or caregiver explicitly records a doctor-patient conversation. The system transcribes the audio, uses an LLM to extract medical instructions, retrieves medication information and matching medicine imagery, and presents the extracted details for human review. Only after confirmation does the app create medication schedules. The Android application then delivers locally scheduled visual and spoken reminders, tracks patient acknowledgement, and notifies a registered family caregiver through WhatsApp when a configured reminder remains unacknowledged.

The product is India-first, with Hindi and English as initial languages. A hybrid architecture combines cloud-based intelligence services with local phone storage and reminder execution.

## 2. Problem statement

After a medical consultation, patients and family members may have difficulty remembering medication names, strengths, timings, food instructions, duration, follow-up appointments, tests, and lifestyle recommendations. Elderly users may also find it difficult to manually enter all of this information into a reminder app. Family caregivers may not be physically present to help every time a reminder is due.

Most basic reminder applications begin with manual data entry and do not connect the original conversation, extraction, medication images, reminder execution, acknowledgement, and family escalation into one workflow.

## 3. Product vision

Help elderly people maintain greater independence in their daily care routine while giving family caregivers practical visibility when important reminders remain unacknowledged.

**Product promise:** Record the conversation, review what the AI understood, receive clear voice and visual reminders, and keep family informed when a reminder needs attention.

## 4. Target users and roles

### 4.1 Primary user — Elderly patient

Needs:
- Very simple screens and large readable text.
- Clear Hindi or English voice announcements.
- Medicine images alongside names and instructions.
- One obvious way to acknowledge a reminder.
- A routine that continues even when the internet is unavailable.

### 4.2 Supporting user — Family caregiver

Needs:
- Help create or review a patient's routine.
- Review extracted instructions before they become active.
- Register a WhatsApp number for alerts.
- Know when an important reminder remains unacknowledged.
- Avoid receiving unnecessary alerts for every normal reminder.

### 4.3 System/service actors

- Google Cloud Speech-to-Text: audio transcription.
- Configurable LLM provider: structured extraction from transcript.
- Medication information/image search provider: enrichment candidates.
- Google Cloud Text-to-Speech: announcement audio generation.
- Supabase: cloud persistence and synchronization.
- Meta WhatsApp Cloud API: caregiver notification delivery.

## 5. Product goals

1. Reduce the amount of manual medication data entry required after a consultation.
2. Convert a recorded consultation into reviewable, structured medical instructions.
3. Make medication cards easier to recognize using matching product/packaging imagery.
4. Create approved reminders with minimal user interaction.
5. Deliver reminders locally without requiring a live network request at the scheduled time.
6. Provide both visual and spoken reminders in Hindi or English.
7. Track acknowledgement and clearly distinguish it from actual medicine consumption.
8. Notify the registered family caregiver when configured escalation conditions are met.

## 6. Non-goals for the hackathon MVP

- Diagnosing conditions or interpreting symptoms as a clinician.
- Recommending, changing, stopping, or adjusting a prescription.
- Automatic detection/proof that a pill was physically consumed.
- Voice-based acknowledgement or natural-language conversations after reminders.
- Always-on or passive microphone recording.
- Fully autonomous medical decision-making.
- Alexa or other smart-speaker integration.
- Full family/caregiver web dashboard.
- Multiple caregiver escalation chains (one primary caregiver is sufficient for MVP).
- Comprehensive support for all Indian languages.
- Hospital EMR/EHR integration, pharmacy ordering, payments, or telemedicine.
- Production-grade medicine catalogue coverage for every Indian brand and formulation.

## 7. Primary user journey

1. Patient/caregiver opens the Android app.
2. User selects or creates the patient profile and configures the primary caregiver contact.
3. User explicitly starts a recording during/after a consultation, with appropriate consent from participants.
4. User stops recording. The app stores the audio safely and uploads it to the backend.
5. Backend transcribes using Google STT with Hindi/English configuration.
6. App shows the transcript and allows correction before extraction.
7. Backend sends the approved transcript text to the configured LLM.
8. LLM returns structured fields with source quotations, confidence, and ambiguity/missing-field indicators.
9. Medication enrichment retrieves matching details and image candidates. The app labels uncertain matches and allows review.
10. Patient/caregiver edits and confirms extracted medicines and schedules.
11. App saves the approved schedules in app-private SQLite and synchronizes them to Supabase.
12. Android schedules local reminders.
13. At the scheduled time, a notification is posted and the reminder screen displays medicine image/name/strength/instructions and speaks a short announcement.
14. Patient taps **Medicine Taken** to acknowledge, or chooses **Snooze**.
15. Acknowledgement is stored locally immediately and synchronized when online.
16. If the reminder remains unacknowledged after configured retries and grace period, backend sends a WhatsApp template notification to the primary caregiver.

## 8. Functional requirements

Priority definitions: **P0** = essential for the hackathon end-to-end MVP; **P1** = useful after the primary flow works; **P2** = future enhancement.

### FR-01 — Patient profile and caregiver setup (P0)

The app must support a basic patient profile and one primary caregiver contact.

Acceptance criteria:
- User can enter patient display name and preferred language.
- User can enter the caregiver name and WhatsApp phone number in international format.
- Required fields are validated.
- The UI explains that the caregiver will receive alerts for configured unacknowledged reminders.
- Patient/caregiver association is enforced by backend authorization.

### FR-02 — Explicit consultation recording (P0)

The app must record audio only after the user explicitly starts recording while the app is in the foreground.

Acceptance criteria:
- Microphone permission is requested when needed.
- The screen visibly indicates recording state and elapsed time.
- User can stop and discard or submit a recording.
- Recording resources are released after stop, failure, or cancellation.
- Recording files are stored in app-private storage and handled under a documented retention policy.
- Recording cannot be started by a reminder, background worker, or hidden process.
- The app reminds the user to obtain appropriate consent from conversation participants.

### FR-03 — Hindi/English transcription (P0)

The backend must send audio to Google Cloud STT and return a transcript.

Acceptance criteria:
- The app supports Hindi and English configuration.
- Transcript is associated with the consultation and patient.
- Loading, success, empty transcript, timeout, quota, unsupported audio, and network errors have explicit states.
- User can inspect and edit the transcript before extraction.
- Mixed Hindi-English performance is tested and documented as a limitation if inaccurate.
- Short-recording synchronous transcription is the first implementation path. Longer audio uses an asynchronous Cloud Storage/batch path when implemented.

### FR-04 — Structured LLM extraction (P0)

The backend must extract medical instructions into schema-validated JSON.

Required extraction fields, where explicitly supported by the transcript:
- Medication name.
- Brand/generic name when stated or verifiably resolved.
- Strength.
- Formulation (tablet, capsule, syrup, etc.).
- Dose/instruction (only if explicitly stated).
- Frequency.
- Time(s) or timing description.
- Before/after food instruction.
- Duration/start/end information.
- Source quotation supporting each extracted field/instruction.
- Confidence and ambiguity/missing-field indicators.
- Appointments, tests, and lifestyle recommendations as separate information types.

Acceptance criteria:
- Output conforms to a versioned schema and is validated on the backend.
- Missing or unclear fields remain null/unknown or are marked `needs_review`.
- The LLM never silently invents dosage, frequency, timing, food instruction, or duration.
- Each medication has one or more source quotations where the transcript supports extraction.
- Malformed LLM output is rejected or safely retried; it is never treated as a confirmed prescription.
- The LLM provider/model can be changed through backend configuration.

### FR-05 — Medicine information and image enrichment (P0)

The backend may retrieve medicine details and image candidates from a configured external provider or trusted source.

Acceptance criteria:
- Search uses medicine name and, when available, strength and formulation.
- Result records include source/provider and retrieval time.
- Image candidates are treated as aids, not proof of identity.
- A match must not be considered verified from image similarity alone.
- If a credible match cannot be found, show a clear unavailable/unverified state rather than a random medicine image.
- The user can review/correct the selected medicine details before activating reminders.
- Image URLs are cached or copied to controlled storage when provider terms and implementation permit; otherwise handle expiry/failure gracefully.

### FR-06 — Human review and prescription confirmation (P0)

No medication schedule can become active without patient/caregiver confirmation.

Acceptance criteria:
- Review screen shows extracted details, source quotation, confidence/uncertainty, and image source/status.
- User can edit, confirm, or reject each medication.
- Required/unclear information is visibly highlighted.
- User can confirm the prescription/routine after review.
- Confirmation records who confirmed and when.
- Changes after confirmation are auditable and update future alarms without rewriting historical reminder events.

### FR-07 — Daily schedule and local persistence (P0)

Approved medication schedules must be stored locally and in the cloud.

Acceptance criteria:
- App-private SQLite stores the data required to execute upcoming reminders without network access.
- Backend/Supabase stores the synchronized cloud record.
- Patient timezone and local wall-clock schedule are preserved.
- Repeated synchronization does not create duplicate schedules or reminder events.
- Schedule edits and cancellations update/rescind pending alarms.

### FR-08 — Background reminder delivery (P0)

The Android app must schedule approved reminders using supported Android APIs.

Acceptance criteria:
- Reminders can fire while the app is not visible, subject to permissions and device policy.
- Exact-alarm and notification permission requirements are checked and explained where applicable.
- Device reboot/app update restoration is implemented and tested where permitted.
- Duplicate reminders are prevented.
- Broadcast receiver work is short; longer operations are handed to WorkManager.
- Reminder content and cached audio are available locally.
- App does not claim unrestricted guaranteed 24/7 execution.

### FR-09 — Visual reminder (P0)

A reminder must show enough information for the patient to understand what the scheduled task concerns.

Acceptance criteria:
- Show medicine image when a reviewed matching image is available.
- Show medicine name, strength/form, scheduled time, and confirmed instruction.
- Use large text, high contrast, clear hierarchy, and large touch targets.
- If the image is unavailable, show a neutral medicine icon and the text details; do not show an unrelated image.

### FR-10 — Voice announcement (P0)

The app must announce the reminder using Google Cloud TTS audio.

Acceptance criteria:
- Hindi and English voice output is supported for configured languages/voices.
- Announcement wording is generated from confirmed schedule data, not a new medical recommendation.
- Audio is generated/cached when possible so an already-approved reminder can be spoken offline.
- Android system TTS can be used as a fallback if cached Cloud TTS audio is unavailable, with the fallback behavior documented.
- Playback respects audio focus and releases resources.

### FR-11 — Acknowledgement and snooze (P0)

The patient acknowledges a reminder using an on-screen button.

Acceptance criteria:
- Primary action is clearly labelled **Medicine Taken** (or equivalent localized wording).
- Tapping immediately persists an acknowledgement locally.
- Duplicate taps are idempotent.
- A separate Snooze action can schedule a later reminder without changing the original medication instructions.
- The system records acknowledgement time and source (app UI).
- Acknowledgement means the patient reported completion; it is not independently verified consumption.

### FR-12 — Reminder state and escalation (P0)

The reminder state machine must distinguish:
- `PENDING`: scheduled and awaiting a patient response.
- `ACKNOWLEDGED`: patient tapped the confirmation action.
- `SNOOZED`: patient requested a later reminder; retain original event linkage.
- `UNCONFIRMED`: no acknowledgement arrived within configured retries/grace period.

Acceptance criteria:
- State transitions are validated and timestamped.
- `UNCONFIRMED` must never be described as definitely not taken.
- Escalation policy is configurable (initial delay, retry interval, maximum attempts/grace period).
- Escalation does not occur for already acknowledged/cancelled events.
- Duplicate escalation is prevented with an idempotency key.

### FR-13 — WhatsApp caregiver notification (P0)

The backend must send a WhatsApp template notification to the configured caregiver when escalation criteria are met.

Acceptance criteria:
- WhatsApp credentials are server-side only.
- Message uses an approved template and supported language.
- Message identifies the task/time and says it remains unacknowledged/unconfirmed.
- Message does not claim confirmed non-consumption or provide medical advice.
- API request status and provider message ID are logged safely.
- Delivery/read status is only reported if confirmed through the relevant provider callback/webhook.
- Failures are logged and can be retried safely.

### FR-14 — Offline reminder operation and sync (P0)

Already-approved schedules must execute locally without an internet connection at reminder time.

Acceptance criteria:
- Reminder details and required image/audio assets are cached when available.
- Acknowledgement is saved locally even when offline.
- An outbox or equivalent retry mechanism syncs events when connectivity returns.
- Conflicts are resolved deterministically and documented.
- Cloud-dependent features (new transcription, LLM extraction, live search, WhatsApp delivery) report that connectivity is needed.

### FR-15 — Optional daily briefing (P1)

A concise morning summary of the day's approved reminders/appointments may be generated from local schedule data. It must not create new medical instructions.

### FR-16 — Additional caregivers/secondary escalation (P1/P2)

Support for multiple family caregivers and secondary escalation may be added after primary caregiver WhatsApp delivery is stable.

### FR-17 — Alexa/smart speaker integration (P2)

Optional smart-speaker announcements are explicitly outside the hackathon MVP.

## 9. Reminder lifecycle and terminology

The system records acknowledgement, not biological consumption. Use the following language consistently:

- **Due:** the scheduled time has arrived.
- **Pending:** waiting for acknowledgement.
- **Acknowledged:** the patient pressed the acknowledgement button.
- **Snoozed:** the patient requested a later reminder.
- **Unconfirmed:** the reminder was not acknowledged within the configured policy.
- **Caregiver alerted:** a WhatsApp notification request was accepted by the provider, or delivered only if delivery is confirmed by a provider status callback.

Avoid labels such as "dose definitely missed" unless the patient/caregiver explicitly reports that outcome through a separately designed feature.

## 10. Non-functional requirements

### Reliability
- Local schedules survive app process termination and device reboot to the extent supported by Android permissions and OS behavior.
- Alarm registration is idempotent.
- The app provides visible remediation when exact-alarm or notification permission is disabled.
- A network outage does not prevent already-approved local reminders.

### Performance
- UI remains responsive during recording upload, transcription, extraction, enrichment, and synchronization.
- Long-running work is off the main thread.
- Upload and API operations show progress and can fail/retry gracefully.
- Reminder screen opens promptly using local data.

### Security and privacy
- Encrypt transport with HTTPS/TLS.
- Restrict access to patient/caregiver records.
- Enable Supabase RLS and test policies.
- Protect backend secrets.
- Minimize stored audio/transcript data and document retention/deletion.
- Do not include sensitive patient information in routine logs or crash reports.
- Obtain appropriate recording consent.

### Accessibility and usability
- Large text and controls suitable for older users.
- High contrast and plain language.
- Avoid dense forms and unnecessary navigation.
- Support Hindi and English UI/announcements where feasible for MVP.
- Use clear status labels and icons with text; do not rely on color alone.

### Maintainability
- Typed API contracts and validated data models.
- Provider adapters for STT, TTS, LLM, medication search, and WhatsApp.
- Unit and integration tests for critical state transitions.
- Clear environment setup and reproducible build instructions.

## 11. Success metrics for the hackathon

Minimum demonstrable success:
- One real consultation recording transcribed by Google STT.
- Structured extraction returns at least two reviewable medication examples when the transcript contains them.
- Human review is required before activation.
- At least one real medicine image candidate is retrieved and source-labelled, or an honest unavailability state is shown.
- Approved schedule persists after app restart.
- One scheduled reminder fires while the app is not in the foreground on a physical device.
- Voice announcement and visual medicine card are shown.
- Acknowledgement updates the event state.
- A deliberately unacknowledged event triggers an actual WhatsApp API request to a configured test recipient.
- No secrets are shipped in the APK or repository.

These are demonstration criteria, not claims of clinical efficacy or production readiness.

## 12. Risks and mitigations

| Risk | Mitigation |
|---|---|
| STT mishears medicine name or dosage | Preserve transcript/source quote; human review; highlight uncertainty. |
| LLM invents missing instruction | Strict schema, null/unknown fields, validation, no activation before confirmation. |
| Similar medicine names/packaging | Match name + strength + form; show source; no image-only identification. |
| Hindi-English code-switching errors | Test representative samples; permit transcript editing; disclose limitations. |
| Android suppresses exact reminders | Explain/request permissions; test physical devices; provide settings guidance; never promise absolute delivery. |
| Internet unavailable at reminder time | Local SQLite schedule, cached image/audio, local alarms. |
| WhatsApp token/template/API failure | Server-side integration, test template early, track request/provider status, honest failure state. |
| Sensitive consultation data exposure | Consent, app-private storage, HTTPS, RLS, access controls, retention policy, redacted logs. |
| 36-hour scope overrun | Protect P0 vertical slice; defer Alexa, dashboard, voice acknowledgement, analytics, and multi-caregiver support. |

## 13. MVP release checklist

- [ ] Android application installs and opens on a physical device.
- [ ] User can configure patient language and caregiver contact.
- [ ] User can manually start/stop recording with a clear recording indicator.
- [ ] Audio reaches backend securely.
- [ ] Google STT returns a transcript.
- [ ] User can edit transcript.
- [ ] LLM returns schema-valid extraction with uncertainty/source support.
- [ ] User reviews/edits/confirms before activation.
- [ ] Medicine details/images are source-labelled and matched cautiously.
- [ ] Approved schedule is persisted in SQLite and Supabase.
- [ ] Local reminder fires in background with permissions granted.
- [ ] Reminder shows visual medicine details and plays voice output.
- [ ] Acknowledgement and snooze work.
- [ ] Unconfirmed escalation policy works without duplicate messages.
- [ ] WhatsApp API test message reaches a configured test recipient.
- [ ] Offline acknowledgement is retained and later synchronized.
- [ ] README includes setup, credentials, build, test, and demo steps.
- [ ] Known limitations are documented; no fake success path remains.
