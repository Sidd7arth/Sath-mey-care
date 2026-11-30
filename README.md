# Caresaar — AI Elderly Care Companion

India-first care companion that turns an explicitly recorded doctor visit into a reviewed medicine routine. The client reminds the patient with a visual card and a spoken announcement, stores acknowledgement locally in SQLite, and asks the backend to WhatsApp one family caregiver when a reminder stays unacknowledged. Cloud services handle transcription, extraction, medicine lookup, speech synthesis, and WhatsApp. Already-approved reminders run from local data without a network connection at reminder time.

## Canonical instructions

- [AGENTS.md](AGENTS.md) — locked product decisions and engineering rules
- [PRD.md](PRD.md) — requirements, acceptance criteria, and safety rules
- [ARCHITECTURE.md](ARCHITECTURE.md) — architecture, data model, APIs, and reliability
- [SKILLS.md](SKILLS.md) — implementation playbooks and phased prompts
- [RESEARCH.md](RESEARCH.md) — Indian medication intelligence APIs & data licensing research
- [docs/ADR/0001-python-project-structure.md](docs/ADR/0001-python-project-structure.md) — Python project structure decision
- [docs/ADR/0002-client-ui-and-auth-foundation.md](docs/ADR/0002-client-ui-and-auth-foundation.md) — Local SQLite core, Foundation shell, and auth decision
- [docs/ADR/0003-android-foundation.md](docs/ADR/0003-android-foundation.md) — Flet packaging for the Android client
- [docs/API.md](docs/API.md) — versioned backend API contract
- [docs/SECURITY.md](docs/SECURITY.md) — security, privacy, and consent review checklist

## Local setup & verification

Requires Python 3.11+ (verified on Python 3.13.1). Keep backend secrets in a local `.env` copied from `.env.example` (never commit `.env` or service-account JSONs).

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e "./backend[dev]" -e "./client[dev]"
```

On Linux/macOS, use `.venv/bin/python -m pip install -e "./backend[dev]" -e "./client[dev]"` (and install `python3-tk` if launching the Tkinter desktop shell).

Run tests, linting, and type checks:

```powershell
.\.venv\Scripts\python.exe -m pytest backend/tests client/tests -v
.\.venv\Scripts\ruff.exe check backend client
.\.venv\Scripts\mypy.exe backend/caresaar_api client/caresaar
```

Run the FastAPI backend (stores runtime SQLite/private audio under `.caresaar_data/`):

```powershell
.\.venv\Scripts\python.exe -m uvicorn caresaar_api.server:app --host 127.0.0.1 --port 8000
```

Run the desktop client shell:

```powershell
.\.venv\Scripts\python.exe -m caresaar.app.shell
```

## Android foundation

The Android home screen opens in English or Hindi. Use **Set up profile** to sign in or create a Supabase email/password account. If the project requires email confirmation, open the confirmation link and return to Caresaar to sign in. After sign-in, save the patient profile. The phone uses the backend's patient ID and stores the profile in app-private SQLite for that account. Android secure storage holds the refresh token, which the app exchanges and rotates when it opens. **Sign out** clears the saved sign-in on the device.

For account access, configure the backend with `AUTH_MODE=supabase`, `SUPABASE_URL`, and `SUPABASE_PUBLISHABLE_KEY`, then expose it over HTTPS. Supply its public HTTPS origin in `client/assets/backend-url.txt` before building the APK. The file is gitignored and should contain only the origin, such as `https://care.example.com`. The app shows an unavailable state when the origin is absent. Enable email sign-up in Supabase Auth to allow first-time users to register.

For email confirmation links on a phone, set the optional backend `SUPABASE_AUTH_REDIRECT_URL` to the public HTTPS URL of `/api/v1/auth/confirmed`. Add that exact URL under **Supabase → Authentication → URL Configuration → Redirect URLs**, then restart the backend. The default Supabase confirmation template with `{{ .ConfirmationURL }}` carries the redirect in new emails. Without a configured redirect, Supabase uses the project's Site URL. Supabase verifies the link before redirecting to the page, which directs the user to sign in to the app.

From the repository root on Linux, install the Android build extra and build a test APK for an ARM64 phone:

```bash
.venv/bin/python -m pip install -e './client[android]'
.venv/bin/flet build apk client --arch arm64-v8a --python-version 3.12
```

Flet prompts for the Flutter SDK, JDK, and Android SDK on the first build. The APK is written to `client/build/apk/caresaar.apk`. To test on a USB-debugging-enabled phone, run `adb devices`, then `adb install -r client/build/apk/caresaar.apk`. Open **Caresaar** and choose **Set up profile**. With a configured backend, sign in, save the profile, and verify that the same profile appears after signing out and back in.

On WSL, Windows `adb.exe` can install the APK on a phone connected to Windows. Use the APK's Windows path from `wslpath -w client/build/apk/caresaar.apk`.

After signing in and saving a profile, open **Record Consultation**. Confirm consent, allow microphone access, and record a short clip. The current Android screen stops at 55 seconds to stay within the backend's 60-second WAV limit. Tap **Upload & Transcribe**, then review and save the text. Leaving the foreground during recording discards the unfinished clip. The device keeps audio in app-private storage and removes the local clip after successful transcription or discard.

To reopen a transcript, choose **Saved transcripts** on the home screen and tap the consultation date. The list includes earlier successfully transcribed and manually saved consultations for the signed-in patient.

Live transcription requires the Google Cloud Speech-to-Text API enabled for the backend project, `GOOGLE_CLOUD_PROJECT_ID`, and `GOOGLE_APPLICATION_CREDENTIALS` pointing to a backend-only credentials file. For local testing, `gcloud auth application-default login` creates an Application Default Credentials file. Set its quota project with `gcloud auth application-default set-quota-project PROJECT_ID` if needed. Use a dedicated service account for shared deployments. The recorder uses Hindi or English based on the app language. **Enter transcript manually** is available when speech-to-text is unavailable.

### Android prescription review handoff

After saving or reopening a transcript, tap **Review Medicines**. The Android shell opens `prescription_review_route(consultation_id)` using the signed-in account's private SQLite database. Tap **Extract medicine instructions** to call the configured LLM, then review the source quotes and approve the schedule when the instructions are clear.

The reminder integration can pass an async `on_schedules_saved(schedule_ids)` handler to `show_home`. The handler receives a tuple of schedule IDs only after the approval response and the SQLite transaction succeed. The approval screen supports fixed daily times and requires the user to review a start date and inclusive last day. It can fill the last day from an explicitly extracted duration once the user enters a start date.

## Database migrations

Supabase PostgreSQL migrations live in [supabase/migrations/0001_initial_schema.sql](supabase/migrations/0001_initial_schema.sql) and include Row Level Security (RLS) policies scoping records to the owning patient user or linked caregiver user. Apply this SQL file in your Supabase SQL Editor before enabling cloud sync. Profile setup currently saves to the backend's SQLite database and the phone.

## Known MVP boundaries & pending external verifications

- **Medication data ([RESEARCH.md](RESEARCH.md)):** ABDM Drug Registry adapter returns `not_configured` until official sandbox credentials/OpenAPI spec are obtained (`MEDICINE_SEARCH_API_KEY`); `MEDICINE_SEARCH_PROVIDER=DEMO` provides explicitly labelled development fixtures only.
- **WhatsApp Cloud API:** `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_TEMPLATE_NAME`, and `WHATSAPP_WEBHOOK_VERIFY_TOKEN` remain unset in `.env` until Meta WhatsApp Business Cloud API is connected; delivery confirmation relies on Meta webhook callbacks (`/api/v1/webhooks/whatsapp`).
- **Supabase Auth:** Live phone sign-in requires a configured Supabase project and an HTTPS backend. The older `SUPABASE_JWT_SECRET` setting supports legacy HS256 verification when the backend has no Supabase Auth endpoint configured.
- **Mobile hardware/OS delivery:** Physical Android device verification (native microphone capture, `AlarmManager`, notification/exact-alarm permissions, Doze/reboot recovery) is not covered by desktop Python runs.
