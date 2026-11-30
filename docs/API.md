# API

Versioned HTTP contract for the Caresaar backend (`backend/caresaar_api`). The backend is the only holder of third-party credentials. Patient-specific routes require `Authorization: Bearer <token>` and authorization by patient/caregiver relationship.

## Standard Error Format

All error responses use a consistent JSON shape without leaking raw upstream secrets or stack traces:

```json
{
  "code": "validation_error",
  "message": "Human-readable safe error message",
  "diagnostic_id": "req-uuid-or-correlation-id",
  "details": {}
}
```

## Endpoints

| Method | Path | Purpose | Status |
|---|---|---|---|
| GET | `/health` | Liveness/readiness check without exposing secrets | Implemented (Phase 1) |
| POST | `/api/v1/auth/sign-up` | Create an email/password account through Supabase Auth | Requires Supabase Auth configuration |
| POST | `/api/v1/auth/sign-in` | Exchange email and password through Supabase Auth | Requires Supabase Auth configuration |
| GET | `/api/v1/auth/confirmed` | Show browser instructions to return to the app after opening a confirmation link | Public HTTPS landing page |
| GET | `/api/v1/patients/me` | Return the caller's primary patient profile or JSON `null` | Implemented |
| POST | `/api/v1/patients/me` | Create the caller's primary profile once or return the existing profile | Implemented |
| POST | `/api/v1/patients` | Create patient profile owned by authenticated caller | Implemented (Phase 2) |
| POST | `/api/v1/consultations` | Create consultation metadata | Implemented (Phase 2) |
| POST | `/api/v1/consultations/:id/audio` | Upload audio securely (max 10 MB, WAV <= 60s sync limit) | Implemented (Phase 2) |
| POST | `/api/v1/consultations/:id/transcribe` | Start transcription via Google Cloud STT | Implemented (Phase 2) |
| GET | `/api/v1/consultations/:id/transcript` | Retrieve transcription result | Implemented (Phase 2) |
| PATCH | `/api/v1/consultations/:id/transcript` | Save user-corrected transcript | Implemented (Phase 2) |
| POST | `/api/v1/consultations/:id/extract` | Request structured extraction | Implemented (Phase 3) |
| GET | `/api/v1/consultations/:id/extraction` | Retrieve extracted candidate instructions | Implemented (Phase 3) |
| POST | `/api/v1/medications/search` | Search/enrich medication candidates | Implemented (Phase 4) |
| POST | `/api/v1/prescriptions/:id/confirm` | Confirm reviewed prescription/schedules | Implemented (Phase 3) |
| PATCH | `/api/v1/schedules/:id` | Auditable edit of confirmed medication schedule | Implemented (Phase 3) |
| GET | `/api/v1/patients/:id/schedule` | Retrieve cloud schedule | Implemented (Phase 5) |
| POST | `/api/v1/reminder-events` | Synchronize local reminder events/acknowledgements | Implemented (Phase 5) |
| GET | `/api/v1/patients/:id/reminder-events` | List synchronized reminder events for a patient | Implemented (Phase 5) |
| POST | `/api/v1/development/reminder-demo/approval` | Bind an approved synthetic occurrence to an isolated development patient and schedule | Development with local authentication only |
| POST | `/api/v1/schedules/:id/tts` | Synthesize neutral reminder audio via Google Cloud TTS | Implemented (Phase 6) |
| POST | `/api/v1/caregivers` | Register or update primary family caregiver contact | Implemented (Phase 7) |
| GET | `/api/v1/patients/:id/caregiver` | Retrieve patient's primary caregiver contact | Implemented (Phase 7) |
| GET | `/api/v1/patients/:id/notifications` | Retrieve caregiver notification attempt statuses | Implemented (Phase 7) |
| POST | `/api/v1/caregivers/whatsapp-test` | Development-only test after authorization | Implemented (Phase 7) |
| GET/POST | `/api/v1/webhooks/whatsapp` | Meta WhatsApp webhook verification & delivery status callbacks | Implemented (Phase 7) |

The Android sign-up and sign-in requests take `email` and `password`. A session contains `user_id` and `access_token`, and both endpoints use `Cache-Control: no-store`. Sign-up returns JSON `null` when Supabase accepts the request without starting a session. The app then prompts the user to check their email for confirmation before signing in. When `SUPABASE_AUTH_REDIRECT_URL` is configured, the backend supplies it to Supabase on sign-up as `redirect_to`. Supabase must allow the exact URL. The public landing page gives sign-in instructions and clears callback values in the browser. Confirmation status is determined by Supabase during sign-in.

The app sends the access token as a bearer token to the patient endpoints. `POST /api/v1/patients/me` accepts the same fields as `POST /api/v1/patients`. Both `/patients/me` methods look up the authenticated user's own profile. If the user already owns multiple profiles, they return the earliest one.


### Reminder speech

`POST /api/v1/schedules/{schedule_id}/tts` accepts a local `HH:MM` and `en`, `en-IN`, `hi` or `hi-IN`. For a patient schedule, the backend checks the actor's access, the active schedule and its approved time. The response includes `schedule_id`, `schedule_version`, `local_time`, `language_code`, `announcement_text`, and `available`. A successful synthesis includes base64 MP3 audio. An unavailable provider returns `available: false` and an `error_code`.

The isolated Android DEMO stores its original local schedule ID, `reminder-demo-schedule`. For speech it uses the reserved fixture UUID `2e2a6e67-67bb-48cd-972f-11c11d7b6fb2` with the development actor `reminder-demo`. This fixture is available only under development with local authentication. The server supplies the fixed version-one practice instruction and uses the normal Google TTS adapter. The phone requests the approved SQLite time and patient language, verifies the returned phrase and metadata, and caches the clip under its local schedule ID.

### Caregiver escalation

Caregiver registration accepts an optional timezone-aware `whatsapp_opt_in_at`. Omission leaves consent unrecorded. The backend clears opt-in timestamps that older registration code inferred from contact creation. Both escalation and the development test-send route check the primary caregiver's recorded opt-in.

Reminder sync checks patient access, the occurrence identity, schedule and deadline. The default deadline is 45 minutes from the scheduled time or 15 minutes from a snoozed time. An offline acknowledgement takes precedence over an earlier unconfirmed action for the same occurrence. A durable reservation prevents a second provider call after concurrent uploads, a lost response or a process restart.

The notifications endpoint returns `request_status`, nullable `delivery_status`, an optional safe `error_code`, and `mocked`. The app displays `ACCEPTED` as submitted. `PENDING` means the submission outcome is unconfirmed. Configuration or consent failures carry a reason. Verified Meta callbacks supply sent, delivered, read or failed. POST callbacks require an `X-Hub-Signature-256` HMAC over the raw body using `WHATSAPP_APP_SECRET`. The subscription challenge uses the separate `WHATSAPP_WEBHOOK_VERIFY_TOKEN`.

The opt-in DEMO binds its SQLite approval via `POST /api/v1/development/reminder-demo/approval` with `occurrence_id`, `scheduled_at`, and `approved_at`. The returned patient, schedule and event UUIDs identify the same approval on retry. This path creates fixed synthetic records under a dedicated development actor. It leaves caregiver registration and consent to the tester. The DEMO uses the normal reminder sync, notification-attempt and webhook endpoints. Its records stay in the development backend's SQLite store.
