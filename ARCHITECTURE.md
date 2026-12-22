# ARCHITECTURE.md — AI Elderly Care Companion

**Status:** MVP architecture baseline  
**Client:** Python package `client/caresaar`  
**Backend:** Python + FastAPI (`backend/caresaar_api`)  
**Cloud data:** Supabase PostgreSQL  
**Architecture:** Hybrid cloud intelligence + local reminder execution

## 1. Architecture summary

The Android app is the primary experience for the elderly patient. It owns user-initiated recording, prescription review, local schedule persistence, reminder execution, visual display, voice playback, and immediate acknowledgement capture.

The backend is the trusted integration boundary. It owns Google Cloud credentials, LLM credentials, medication search credentials, WhatsApp credentials, request validation, AI orchestration, external API calls, cloud persistence, and caregiver escalation.

Python's SQLite module stores the data required to deliver already-approved reminders offline. Backend SQLite holds consultation, approval, reminder and audit records used by FastAPI. A durable outbox mirrors approved schedules and reminder updates to Supabase PostgreSQL when configured. The phone's approved schedule is authoritative for immediate device execution.

The product does not run an always-on AI loop. Android scheduled APIs wake the app for discrete reminder work. The system is best-effort within Android permissions and device behavior, not a guarantee of unrestricted 24/7 execution.

## 2. Architecture goals

- Reliable core journey from recording to caregiver notification.
- Local reminder execution independent of network availability at reminder time.
- Safe separation between AI extraction and human-approved medication schedules.
- No sensitive credentials in the Android client.
- Testable provider adapters for external integrations.
- Idempotent scheduling, synchronization, and notification escalation.
- Small, shippable MVP architecture with clear future extension points.

## 3. High-level context diagram

```mermaid
flowchart TD
    Patient[Patient / Elderly User]
    Caregiver[Family Caregiver]
    Android[Python client\nclient/caresaar]
    LocalDB[(Local database)]
    Alarm[Reminder engine\nscheduling package]
    API[Python API\nFastAPI]
    DB[(Supabase PostgreSQL)]
    STT[Google Cloud Speech-to-Text]
    LLM[Configurable LLM Provider]
    Med[Medication Search / Image Provider]
    TTS[Google Cloud Text-to-Speech]
    WA[Meta WhatsApp Cloud API]

    Patient --> Android
    Caregiver --> Android
    Android <--> LocalDB
    LocalDB --> Alarm
    Android -->|HTTPS audio / API requests| API
    API --> STT
    API --> LLM
    API --> Med
    API --> TTS
    API <--> DB
    API --> WA
    Alarm --> Patient
    WA --> Caregiver
```

## 4. Key architecture decisions

| Decision | Choice | Reason |
|---|---|---|
| Primary client | Native Android | Recording, local notifications, alarms, TTS playback, and background scheduling are core requirements. |
| UI | Python modules in `client/caresaar` | Same layered client as the accepted Python structure ADR. |
| Local database | Local database in `data/local` | Durable local schedules and acknowledgement state. |
| Reminder timing | `scheduling` package | Time-based local reminder delivery. |
| Deferred/background sync | `scheduling/worker` and `data/sync` | Retryable upload/synchronization work that does not need to run at an exact wall-clock second. |
| Backend | Python + FastAPI | Typed API boundary and provider adapters. See `docs/ADR/0001-python-project-structure.md`. |
| Cloud database | Supabase PostgreSQL | Relational data and access control/RLS. |
| AI orchestration | Backend-only adapters | Protect credentials and allow provider replacement. |
| Reminder authority | Local database + scheduling package | A previously approved reminder should work offline. |
| Caregiver channel | WhatsApp Cloud API | Direct family notification through the selected MVP channel. |

Any material change requires an ADR.

## 5. Client architecture

Use a layered Python package. The import root is `caresaar`.

```text
client/caresaar/
├── app/                 # Application class, app configuration
├── core/
│   ├── network/         # API client, connectivity
│   ├── permissions/     # Microphone, notifications, exact alarms
│   ├── error/           # Domain/UI error mapping
│   ├── time/            # Clock, timezone helpers
│   └── ui/              # Shared theme, typography, components
├── data/
│   ├── local/           # SQLite database and persistence
│   ├── remote/          # API DTOs and API service interfaces
│   ├── repository/      # Implementations and synchronization
│   └── sync/            # Outbox, retry, conflict handling
├── domain/
│   ├── model/           # Domain models
│   └── usecase/         # Review, confirm, schedule, acknowledge
├── audio/
│   ├── recording/      # MediaRecorder wrapper and state
│   ├── upload/          # Upload coordinator
│   └── playback/        # Cached audio playback and system TTS fallback
├── scheduling/
│   ├── alarm/           # AlarmManager registration/cancellation
│   ├── receiver/        # Reminder and boot receivers
│   ├── worker/          # Sync and deferred tasks
│   └── state/           # Reminder state transitions
├── feature/
│   ├── home/
│   ├── recording/
│   ├── transcript/
│   ├── prescriptionreview/
│   ├── medicines/
│   ├── reminders/
│   └── caregiver/
└── navigation/
```

### 5.1 UI screens

1. **Onboarding/profile:** patient name, preferred language, caregiver contact, permission explanation.
2. **Home:** next reminder, today's schedule, consultation entry point, status summary.
3. **Recording:** explicit start/stop, timer, recording indicator, discard/submit.
4. **Transcript:** transcription status, editable transcript, retry/error state.
5. **Prescription review:** extracted medicines, source quotations, uncertain fields, image/source candidate, edit/confirm/reject.
6. **Medicines:** confirmed medicine cards and schedule information.
7. **Reminder:** large medicine image, name/strength/form, schedule, spoken reminder, `Medicine Taken`, `Snooze`.
8. **Caregiver settings:** primary caregiver phone, notification consent/explanation, escalation configuration.

The elderly-facing flow should minimize typing and keep the primary action obvious. Caregiver editing can be more information-dense, but should remain usable on a phone.

### 5.2 Recording flow

- User opens the recording screen.
- App requests microphone permission if not already granted.
- App explains that the conversation must be recorded with appropriate participant consent.
- User taps Start; recording begins only while the app is in a permitted foreground state.
- User taps Stop; recorder releases resources and writes the completed file to app-private storage.
- User can discard or submit.
- Upload is executed asynchronously with progress/error state.
- Audio file is deleted according to configured retention after processing or explicit user deletion, subject to product policy.

Do not initiate microphone capture from background receivers, notifications, alarms, or a permanent service.

### 5.3 Local reminder engine

Responsibilities:
- Persist approved schedules and reminder event IDs in app-private SQLite.
- Convert each due time to a correctly scoped alarm request.
- Schedule/cancel alarms idempotently.
- Receive alarm broadcasts and check the approved occurrence in SQLite before posting a generic notification.
- Post a notification with a PendingIntent to open the reminder screen.
- Start short audio playback only in a platform-appropriate user-visible context and respect Android execution/audio restrictions.
- Handle acknowledgement and snooze actions and write them to SQLite immediately.
- Drain saved actions while the app is open. WorkManager synchronization is planned for closed-app operation.
- Restore future alarms after reboot or app update where permitted.

Do not perform network calls, LLM work, image lookup, or long-running operations inside a BroadcastReceiver.

#### Reminder identity and duplicate prevention

Use a stable identifier derived from (or stored against) the schedule and scheduled occurrence. Persist it before registering the alarm. The same occurrence must not create multiple notifications after repeated scheduling or synchronization.

#### Exact alarm and notifications

Check the current Android version, target SDK, exact-alarm policy, and notification permission requirements. If the required permission is not available, explain the limitation and offer the appropriate settings flow. Do not silently state that a precise reminder is guaranteed.

#### Timezones

Store event timestamps in UTC and retain the patient's IANA timezone and local schedule rule. Define whether a daily reminder follows local wall-clock time after timezone travel. For the MVP, use the configured patient timezone and reschedule on timezone/time changes where appropriate. Test `Asia/Kolkata` as the primary demo timezone.

### 5.4 TTS and offline media

- Backend calls Google Cloud TTS to generate audio for an approved reminder phrase.
- The audio asset is associated with schedule version, language, voice configuration, and phrase hash.
- App downloads/caches audio before reminder time where possible.
- Audio is stored in app-private storage and deleted/replaced when the schedule or wording changes.
- At reminder time, play cached audio without a network request.
- If cached audio is unavailable, use Android system TTS if configured and available; otherwise show the visual reminder and a clear audio-unavailable state.
- Keep announcement wording neutral and derived only from confirmed instructions.

## 6. Backend architecture

Suggested structure:

```text
backend/caresaar_api/
├── app.py
├── server.py
├── config/
├── routes/
├── controllers/
├── middleware/
│   ├── auth.py
│   ├── error_handler.py
│   ├── rate_limit.py
│   └── upload_validation.py
├── schemas/
├── services/
│   ├── transcription/
│   │   ├── transcription_service.py
│   │   └── google_stt_adapter.py
│   ├── extraction/
│   │   ├── extraction_service.py
│   │   ├── llm_adapter.py
│   │   └── extraction_schema.py
│   ├── medication/
│   │   ├── medication_search_service.py
│   │   └── image_provider_adapter.py
│   ├── speech/
│   │   ├── tts_service.py
│   │   └── google_tts_adapter.py
│   ├── notifications/
│   │   ├── escalation_service.py
│   │   └── whatsapp_adapter.py
│   └── storage/
├── repositories/
├── jobs/
└── utils/
```

### 6.1 API boundary

The backend is the only place that holds third-party credentials. Android calls authenticated backend endpoints over HTTPS.

Suggested MVP endpoints (final request/response shapes must be documented in `docs/API.md`):

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness/readiness check without exposing secrets. |
| POST | `/api/v1/consultations` | Create consultation metadata. |
| POST | `/api/v1/consultations/:id/audio` | Upload audio securely. |
| POST | `/api/v1/consultations/:id/transcribe` | Start transcription. |
| GET | `/api/v1/consultations/:id/transcript` | Retrieve transcription result. |
| PATCH | `/api/v1/consultations/:id/transcript` | Save user-corrected transcript. |
| POST | `/api/v1/consultations/:id/extract` | Request structured extraction. |
| GET | `/api/v1/consultations/:id/extraction` | Retrieve extracted candidate instructions. |
| POST | `/api/v1/medications/search` | Search/enrich medication candidates. |
| POST | `/api/v1/prescriptions/:id/confirm` | Confirm reviewed prescription/schedules. |
| GET | `/api/v1/patients/:id/schedule` | Retrieve cloud schedule. |
| POST | `/api/v1/reminder-events` | Synchronize local reminder events/acknowledgements. |
| POST | `/api/v1/caregivers/whatsapp-test` | Development-only test after authorization. |
| POST | `/api/v1/webhooks/whatsapp` | Receive provider status callbacks if configured. |

Use versioned API paths. Require auth and patient authorization for all patient-specific endpoints. Validate request size and schema.

### 6.2 Integration adapters

Implement provider interfaces so the rest of the backend is not coupled to one provider's SDK response shape.

Example interfaces (illustrative Python):

```python
class SpeechToTextProvider(Protocol):
    async def transcribe(self, data: TranscriptionInput) -> TranscriptionResult: ...

class LanguageModelProvider(Protocol):
    async def extract(self, data: ExtractionInput) -> dict: ...

class TextToSpeechProvider(Protocol):
    async def synthesize(self, data: TtsInput) -> TtsAsset: ...

class MedicationSearchProvider(Protocol):
    async def search(self, data: MedicationSearchInput) -> list[MedicationCandidate]: ...

class CaregiverNotificationProvider(Protocol):
    async def send_template(self, data: CaregiverAlertInput) -> NotificationSubmission: ...
```

Every adapter must normalize errors, use timeouts, and redact sensitive request/response data from logs.

## 7. Data model

The following is a logical starting point. The actual storage definitions are the Supabase migrations and the backend and phone SQLite schemas.

### 7.1 Core entities

#### `patients`
- `id` UUID primary key.
- `display_name` text.
- `preferred_language` (`hi` or `en` initially).
- `timezone` IANA timezone string; default should be explicit, not assumed from device.
- `created_at`, `updated_at`.

#### `caregivers`
- `id` UUID primary key.
- `patient_id` FK.
- `display_name` text.
- `phone_e164` text.
- `is_primary` boolean.
- `whatsapp_opt_in_at` timestamp/consent record where applicable.
- `created_at`, `updated_at`.

#### `consultations`
- `id` UUID primary key.
- `patient_id` FK.
- `recording_storage_key` nullable text; never expose a public audio URL by default.
- `transcript_text` text.
- `detected_language` text.
- `transcription_status` enum/text.
- `recorded_at`, `created_at`, `updated_at`.
- `retention_delete_at` nullable timestamp.

#### `prescriptions`
- `id` UUID primary key.
- `patient_id` FK.
- `consultation_id` FK.
- `status`: `DRAFT`, `NEEDS_REVIEW`, `CONFIRMED`, `REJECTED`, `SUPERSEDED`.
- `confirmed_by` nullable user/caregiver ID.
- `confirmed_at` nullable timestamp.
- `created_at`, `updated_at`.

#### `medications`
- `id` UUID primary key.
- `patient_id` FK.
- `prescription_id` FK.
- `name`, `brand_name`, `generic_name` nullable text.
- `strength`, `formulation` nullable text.
- `image_url` nullable text.
- `image_source` nullable text.
- `image_match_status` (`VERIFIED_TEXT_MATCH`, `CANDIDATE`, `UNAVAILABLE`, etc.; final enum may be refined).
- `source_quote` text.
- `extraction_confidence` numeric nullable.
- `review_status` text.
- `created_at`, `updated_at`.

#### `medication_schedules`
- `id` UUID primary key.
- `medication_id` FK.
- `patient_id` FK (denormalized for authorization/query efficiency, with consistency constraint/validation).
- `frequency` structured text/JSON or normalized recurrence fields.
- `local_times` structured list or child table.
- `food_instruction` nullable text.
- `start_date`, `end_date` nullable dates.
- `timezone` IANA timezone.
- `is_active` boolean.
- `confirmed_at` timestamp.
- `schedule_version` integer.
- `created_at`, `updated_at`.

#### `reminder_events`
- `id` UUID primary key.
- `patient_id` FK.
- `schedule_id` FK.
- `scheduled_at_utc` timestamp.
- `scheduled_local_time` text/date-time context as needed.
- `status`: `PENDING`, `ACKNOWLEDGED`, `SNOOZED`, `UNCONFIRMED`, `CANCELLED`.
- `acknowledged_at` nullable timestamp.
- `snoozed_until` nullable timestamp.
- `unconfirmed_at` nullable timestamp.
- `escalation_status` text.
- `idempotency_key` unique.
- `created_at`, `updated_at`.

#### `notification_attempts`
- `id` UUID primary key.
- `reminder_event_id` FK.
- `channel` (WhatsApp initially).
- `provider_message_id` nullable text.
- `request_status` text.
- `delivery_status` nullable text.
- `attempted_at` timestamp.
- `error_code` nullable text.
- `idempotency_key` unique.

#### `audit_events`
- `id` UUID primary key.
- `patient_id` FK.
- `actor_id` nullable user ID.
- `entity_type`, `entity_id`, `action`.
- `before_data`, `after_data` minimized JSON where appropriate.
- `created_at` timestamp.

Avoid retaining unnecessary transcript/audio copies in audit records.

### 7.2 Local SQLite tables

SQLite should contain at least:
- Patient profile/cache.
- Confirmed medication records.
- Confirmed medication schedules.
- Reminder occurrences/events.
- Cached media/audio metadata.
- Sync outbox operations.
- Last successful synchronization metadata.

Never use an in-memory list as the only storage for an approved schedule.

## 8. Structured LLM extraction contract

The extraction provider must return a versioned structure, which is validated by backend code before it reaches Android.

Illustrative JSON:

```json
{
  "schema_version": "1.0",
  "language": "hi-IN",
  "medications": [
    {
      "name": "Example Medicine",
      "brand_name": null,
      "generic_name": null,
      "strength": "500 mg",
      "formulation": "tablet",
      "dose_instruction": null,
      "frequency": "twice_daily",
      "times": ["09:00", "20:00"],
      "food_instruction": "after_food",
      "duration_days": 5,
      "source_quotes": ["Example source sentence from transcript"],
      "confidence": 0.91,
      "needs_review": false,
      "missing_fields": []
    }
  ],
  "appointments": [],
  "tests": [],
  "lifestyle_instructions": [],
  "global_warnings": []
}
```

This is a schema illustration, not medical content or a sample prescription to use in production.

Rules:
- The model may normalize wording but must not add clinical content.
- Do not calculate a dose or infer a duration unless explicitly stated and the intended meaning is unambiguous.
- A requested clock time should only be set when supported by the source; otherwise retain a human-readable timing description and require review.
- `confidence` is a model signal, not a clinical safety guarantee.
- Backend validation must reject unknown enum values and malformed types.
- A human-approved prescription is a separate entity/state from model extraction output.

## 9. Primary sequence diagrams

### 9.1 Recording to confirmed schedule

```mermaid
sequenceDiagram
    actor User
    participant App as Android App
    participant API as Backend API
    participant STT as Google STT
    participant LLM as LLM Provider
    participant Med as Medicine Search
    participant DB as Supabase

    User->>App: Start recording
    User->>App: Stop recording
    App->>API: Upload audio
    API->>STT: Transcribe audio
    STT-->>API: Transcript
    API-->>App: Transcript for review
    User->>App: Edit/approve transcript
    App->>API: Request extraction
    API->>LLM: Extract structured fields
    LLM-->>API: Candidate JSON
    API->>API: Validate schema and uncertainty
    API-->>App: Candidate instructions
    App->>API: Search/enrich medication candidates
    API->>Med: Search by name/strength/form
    Med-->>API: Details/image candidates
    API-->>App: Enriched candidates with sources
    User->>App: Review and confirm
    App->>DB: Save confirmed cloud records
    App->>App: Persist confirmed schedules in SQLite
    App->>App: Register local alarms
```

### 9.2 Reminder to caregiver escalation

```mermaid
sequenceDiagram
    participant Alarm as Android AlarmManager
    participant Receiver as Reminder Receiver
    participant LocalDB as Local SQLite
    participant App as Reminder UI / Notification
    participant Sync as Outbox sync
    participant API as Backend
    participant WA as WhatsApp Cloud API
    actor Patient
    actor Caregiver

    Alarm->>Receiver: Scheduled occurrence fires
    Receiver->>LocalDB: Check the approved occurrence
    Receiver->>App: Post reminder notification
    Patient->>App: Tap Medicine Taken
    App->>LocalDB: Persist ACKNOWLEDGED immediately
    App->>Sync: Enqueue acknowledgement sync
    Sync->>API: Sync event when online
    Note over Alarm,App: If no acknowledgement, local retry policy advances event state
    Sync->>API: Submit eligible UNCONFIRMED event
    API->>WA: Send approved template
    WA-->>API: Provider submission result
    API-->>Caregiver: WhatsApp notification (subject to provider delivery)
```

The actual design may split unconfirmed detection between local scheduling and backend reconciliation. Choose one clear owner for each transition and document it to avoid double escalation.

## 10. Synchronization design

### 10.1 Local-first reminder execution

- Confirmed schedules are saved in app-private SQLite before alarm registration.
- The app can show and acknowledge a reminder offline.
- Local alarm and UI logic do not call the cloud to obtain reminder text/image at due time.
- Acknowledgement is written to SQLite first, then synchronized.

### 10.2 Outbox pattern

When an offline-capable action occurs (for example, acknowledgement):

1. Update the local event state in a SQLite transaction.
2. Insert an outbox row with unique operation ID and payload version.
3. Try the saved action after the user acts or the app returns to the foreground. Closed-app sync will use WorkManager.
4. Backend accepts idempotent operation.
5. Mark outbox operation complete after a valid server response.
6. Retry with bounded exponential backoff when offline/transient failure occurs.

### 10.3 Conflicts

- A patient acknowledgement must not be overwritten by an older cloud `PENDING` state.
- Use event IDs, schedule versions, update timestamps, and idempotency keys.
- Prescription/schedule edits require a version increment and audit event.
- If a confirmed schedule changes while the device is offline, show the conflict and apply a documented policy rather than silently choosing stale data.

## 11. WhatsApp escalation design

- Android never holds the WhatsApp access token.
- Backend validates the reminder event, caregiver association, consent/configuration, escalation eligibility, and idempotency key.
- Backend sends an approved template message using the configured WhatsApp Cloud API version.
- Message wording must say the reminder is **unacknowledged** or **unconfirmed**.
- Persist request result and provider message ID.
- Where supported, receive provider status callbacks and update delivery status.
- Do not claim delivery solely because the API accepted the send request.
- Use a test recipient/template during development; verify current Meta requirements before release.

Illustrative message (actual template must be approved/configured):

> A reminder for your family member is still unacknowledged. Task: {{task}}. Scheduled time: {{time}}. Please contact them to check whether assistance is needed.

## 12. Medication information and image retrieval

- Search from extracted medication text and any explicit strength/form.
- Prefer authoritative or reputable sources and providers whose terms permit the intended use.
- Return source name, source URL, retrieval timestamp, and match attributes.
- Separate medicine information from patient-specific prescription instructions.
- Treat image selection as an aid; it cannot verify a medicine on its own.
- Do not download/copy images where provider terms do not permit it. Cache only when permitted and use secure app storage.
- If the match is ambiguous, show candidates with a review warning or show no image.
- Do not invent an image URL or silently substitute another product.

## 13. Recording and transcription pipeline

MVP sequence:
1. Android captures a user-initiated recording and records metadata (duration, MIME type, size, language preference).
2. Backend authenticates and validates upload.
3. Audio is stored in private temporary/object storage if needed by the chosen STT API path.
4. Google STT processes the audio.
5. Backend stores transcript/status and returns a result.
6. User edits transcript before extraction.
7. Raw recording follows defined retention/deletion behavior.

Short synchronous requests should be the first implementation path. Longer recordings should use the provider's asynchronous/batch recognition flow and cloud object storage after the short path works. Confirm current Google API duration, size, encoding, quota, and storage requirements during implementation; do not hardcode assumptions from this document.

## 14. API security and data access

- Use HTTPS.
- Authenticate all patient-specific endpoints.
- Authorize by patient/caregiver relationship, not merely by possession of a patient ID.
- Use Supabase RLS for user-facing access.
- Keep Supabase service-role and external provider keys backend-only.
- Restrict audio upload MIME type, maximum size, duration, and rate.
- Use short-lived signed URLs for private object access when needed.
- Do not return raw provider error payloads or secrets to Android.
- Redact audio/transcript/phone data from logs.
- Add audit records for confirmation, prescription edit, schedule change, and caregiver contact change.
- Include data retention and deletion endpoints/operations in the product policy before production use.

## 15. Deployment and environments

### Environments

- `local`: Android emulator/physical device + local backend.
- `staging`: test Supabase project, test WhatsApp recipient/template, restricted test data.
- `production`: separate credentials, least privilege, monitoring, retention policy, and release signing.

### Backend deployment

Deploy the Python service to a host that supports HTTPS, environment variables/secrets, logs, and reliable outbound API calls. Render is an option, but the architecture should not depend on one host.

### Android configuration

- Use build variants or secure configuration injection for API base URL.
- Never include backend secret keys in BuildConfig or resources.
- Use a debug build for device testing and a signed release build for distribution.

### Supabase

- Use migrations committed to source control.
- Apply RLS policies and test access boundaries.
- Separate staging/production projects.

## 16. Observability and diagnostics

Record operational metadata without sensitive content:
- Request/correlation ID.
- Operation type and duration.
- Provider adapter name and result category.
- Error code/category.
- Consultation/reminder IDs (opaque IDs only).
- Retry count.
- WhatsApp provider message ID/status where applicable.

Do not log raw audio, full medical transcripts, access tokens, service account JSON, or unredacted caregiver phone numbers.

Provide internal diagnostic screens/logs for:
- Microphone permission and last recording/upload status.
- Last transcription status.
- Current schedule sync time.
- Notification/exact-alarm readiness.
- Next scheduled reminder.
- Last reminder event state.
- Last WhatsApp request status (not falsely labelled as delivered).

## 17. Key failure handling

| Failure | Expected behavior |
|---|---|
| Microphone permission denied | Explain permission requirement; do not attempt recording. |
| Recording interrupted | Preserve safe state and offer retry/discard; do not submit a partial file as complete without user confirmation. |
| STT unavailable/quota error | Keep recording securely, show retry/error; do not fabricate transcript. |
| LLM malformed/uncertain output | Validate, mark needs review, offer retry/edit; do not activate schedule. |
| Medicine search returns weak match | Show unverified/unavailable state; no random image. |
| TTS generation fails | Keep visual reminder; use documented system-TTS fallback if available. |
| Network unavailable at reminder time | Execute from SQLite and cached assets. |
| Exact-alarm permission unavailable | Explain less precise behavior or required settings; do not claim exact timing. |
| Phone reboot | Restore previously registered future alarms after checking SQLite where the platform permits. |
| WhatsApp request fails | Record failure and retry safely; do not show success. |
| Duplicate retry/webhook | Idempotency key prevents duplicate escalation/state changes. |

## 18. Testing strategy

### Android unit tests
- Reminder state transitions.
- Daily/weekly schedule calculation.
- Timezone and local-time handling.
- Snooze behavior.
- Duplicate alarm prevention.
- SQLite persistence and outbox replay.
- Schedule edit/cancel behavior.

### Android device/instrumentation tests
- Microphone permission and real recording.
- Upload from physical device.
- Notification permission.
- Exact-alarm permission/settings behavior.
- Reminder while app is backgrounded/closed.
- Screen-off and battery restrictions on target device.
- Device reboot/app update recovery.
- Audio playback and audio focus.
- Reminder acknowledgement via notification/activity.

### Backend tests
- Schema validation for LLM output.
- Missing/ambiguous fields remain unresolved.
- STT/TTS provider adapter errors/timeouts.
- Medication candidate matching and source metadata.
- Auth and patient authorization.
- RLS access checks.
- Idempotent reminder sync/escalation.
- WhatsApp template request construction and failure mapping.

### End-to-end tests
- Record → transcribe → edit → extract → enrich → confirm → schedule → reminder → acknowledge.
- Same flow with one unacknowledged event and actual WhatsApp test delivery.
- Offline reminder and offline acknowledgement followed by sync.

## 19. Future extensions (not MVP)

- Additional Indian languages.
- Multiple caregivers and secondary escalation.
- Family web dashboard.
- Daily health briefing from confirmed schedule data.
- Voice acknowledgement.
- Alexa/smart-speaker announcements.
- Pharmacy/catalogue integrations.
- More advanced appointment and test management.
- Patient history and analytics with appropriate consent/security.

## 20. Architecture Definition of Done

- Android can execute a previously approved reminder offline.
- Cloud services handle intelligence and external delivery without leaking credentials.
- Human confirmation separates LLM suggestions from active schedules.
- Reminder states represent acknowledgement honestly.
- Retry/sync/escalation are idempotent.
- Key security boundaries and failure cases have tests.
- `AGENTS.md`, `PRD.md`, `SKILLS.md`, and API documentation remain consistent with the implementation.
