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
| POST | `/api/v1/auth/refresh` | Rotate a saved session through Supabase Auth | Requires Supabase Auth configuration |
| GET | `/api/v1/auth/confirmed` | Show browser instructions to return to the app after opening a confirmation link | Public HTTPS landing page |
| GET | `/api/v1/patients/me` | Return the caller's primary patient profile or JSON `null` | Implemented |
| POST | `/api/v1/patients/me` | Create the caller's primary profile once or return the existing profile | Implemented |
| POST | `/api/v1/patients` | Create patient profile owned by authenticated caller | Implemented (Phase 2) |
| POST | `/api/v1/consultations` | Create consultation metadata | Implemented (Phase 2) |
| POST | `/api/v1/consultations/:id/audio` | Upload audio securely (max 10 MB, WAV <= 60s sync limit) | Implemented (Phase 2) |
| POST | `/api/v1/consultations/:id/transcribe` | Start transcription via Google Cloud STT | Implemented (Phase 2) |
| GET | `/api/v1/consultations/:id/transcript` | Retrieve transcription result | Implemented (Phase 2) |
| GET | `/api/v1/patients/:id/transcripts` | List saved consultation dates and IDs for a patient | Implemented (Phase 2) |
| PATCH | `/api/v1/consultations/:id/transcript` | Save user-corrected transcript | Implemented (Phase 2) |
| POST | `/api/v1/consultations/:id/extract` | Request structured extraction | Implemented (Phase 3) |
| GET | `/api/v1/consultations/:id/extraction` | Retrieve extracted candidate instructions | Implemented (Phase 3) |
| POST | `/api/v1/medications/search` | Search/enrich medication candidates | Implemented (Phase 4) |
| POST | `/api/v1/prescriptions/:id/confirm` | Confirm reviewed prescription/schedules | Implemented (Phase 3) |
| PATCH | `/api/v1/schedules/:id` | Auditable edit of confirmed medication schedule | Implemented (Phase 3) |
| GET | `/api/v1/patients/:id/schedule` | Retrieve cloud schedule | Implemented (Phase 5) |
| POST | `/api/v1/reminder-events` | Synchronize local reminder events/acknowledgements | Implemented (Phase 5) |
| GET | `/api/v1/patients/:id/reminder-events` | List synchronized reminder events for a patient | Implemented (Phase 5) |
| POST | `/api/v1/schedules/:id/tts` | Synthesize neutral reminder audio via Google Cloud TTS | Implemented (Phase 6) |
| POST | `/api/v1/caregivers` | Register or update primary family caregiver contact | Implemented (Phase 7) |
| GET | `/api/v1/patients/:id/caregiver` | Retrieve patient's primary caregiver contact | Implemented (Phase 7) |
| GET | `/api/v1/patients/:id/notifications` | Retrieve caregiver notification attempt statuses | Implemented (Phase 7) |
| POST | `/api/v1/caregivers/whatsapp-test` | Development-only test after authorization | Implemented (Phase 7) |
| GET/POST | `/api/v1/webhooks/whatsapp` | Meta WhatsApp webhook verification & delivery status callbacks | Implemented (Phase 7) |

The Android sign-up and sign-in requests take `email` and `password`. A session contains `user_id`, `access_token`, and `refresh_token` when supplied by Supabase. The refresh endpoint takes `refresh_token` and returns a rotated session. All session responses use `Cache-Control: no-store`. Sign-up returns JSON `null` when Supabase accepts the request without starting a session. The app then prompts the user to check their email for confirmation before signing in. When `SUPABASE_AUTH_REDIRECT_URL` is configured, the backend supplies it to Supabase on sign-up as `redirect_to`. Supabase must allow the exact URL. The public landing page gives sign-in instructions and clears callback values in the browser. Confirmation status is determined by Supabase during sign-in.

The app sends the access token as a bearer token to the patient endpoints. `POST /api/v1/patients/me` accepts the same fields as `POST /api/v1/patients`. Both `/patients/me` methods look up the authenticated user's own profile. If the user already owns multiple profiles, they return the earliest one.

Transcript history returns `items` with `consultation_id` and `recorded_at`, newest first. It accepts `limit` and `offset` and returns `next_offset` when another page exists. Use the consultation transcript endpoint to open an entry. Transcript responses use `transcript_text` for the current text and `original_transcript_text` for the original speech-to-text result when available. The authenticated `PATCH` can also save a manually entered transcript for a consultation without audio. It sets `edited_by_user` and leaves `original_transcript_text` empty if there was no original speech-to-text result. A new transcription request returns HTTP 409 after a user edit so the reviewed text is preserved.

### Prescription review

Pass the consultation UUID to `/consultations/{consultation_id}/extract` after saving the reviewed transcript. Extraction uses the current transcript and returns review candidates with source quotes and missing-field flags. The backend preserves the first successful STT transcript separately. An extraction request for an already approved consultation returns its existing prescription.

`POST /prescriptions/{prescription_id}/confirm` takes `confirmed_by` and the medications explicitly included in the final review. For each included candidate, send its `medication_id`, `name`, `strength`, `formulation`, `dose_instruction`, `frequency`, `local_times`, `food_instruction`, `start_date`, `end_date`, and `timezone`. Candidates omitted from a successful approval are marked rejected. A replay of the same approval with the same candidate IDs returns the same schedules until a schedule is edited.

Use an inclusive start and end date (`YYYY-MM-DD`) in the patient's timezone. Use distinct 24-hour `HH:MM` local times. Supported recurrence is `daily` at the listed times, or `once_daily`, `twice_daily`, `three_times_daily`, and `four_times_daily` with the corresponding number of times. For food, send `before_food`, `after_food`, `with_food`, or `any` based on the reviewed instructions. Confirmation, schedule reads, and schedule edits return `start_date` and `end_date`. Older schedules may have null dates.
