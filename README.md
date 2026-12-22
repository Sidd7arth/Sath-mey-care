# Caresaar — AI Elderly Care Companion

India-first care companion that turns an explicitly recorded doctor visit into a reviewed medicine routine. The client reminds the patient with a visual card and a spoken announcement, stores acknowledgement locally in SQLite, and asks the backend to WhatsApp one family caregiver when a reminder stays unacknowledged. Cloud services handle transcription, extraction, medicine lookup, speech synthesis, and WhatsApp. Already-approved reminders run from local data without a network connection at reminder time.

## Run the hackathon submission

From the root of a fresh clone, run this command with Docker Compose 2.24 or newer.

```sh
docker compose up --build
```

Open **[http://localhost:3000](http://localhost:3000)**. The first build downloads the Python base image and backend dependencies. The app starts without a `.env` file, Android SDK, account, or API keys.

On **Your care routine**, switch between English and हिन्दी. Select **Everyone agrees to be recorded**, start a short consultation, stop it, and play it back. You can also type notes, choose **Review transcript**, and edit them. The browser keeps both the clip and text in this tab until you discard them, refresh, or leave. Microphone access requires localhost or HTTPS and browser permission. Switching away during recording discards the unfinished clip.

The Android app handles Google transcription, medicine extraction and approval, phone alarms, and caregiver alerts. These use the backend settings in [.env.example](.env.example) as applicable. The browser displays the speech configuration status and keeps drafts in memory. The same loopback port serves the FastAPI backend at [/health](http://localhost:3000/health). Run `docker compose down` to stop. Backend state lives in the Docker volume `care-data`. For phone access, deploy behind an HTTPS reverse proxy with persistent storage and use a single Uvicorn worker for the SQLite-backed service.

The [project history](https://github.com/Sidd7arth/Sath-mey-care/commits/main/) includes the consultation recorder, transcript history, medicine review, reminder scheduling, and caregiver escalation. To inspect the product changes since the initial MVP, run `git diff --stat b4b8509 HEAD -- backend/caresaar_api client/caresaar client/android-alarm`.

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

If Windows denies access to pytest's system temp directory, append `--basetemp .venv/pytest-run` to the test command. Choose a disposable directory because pytest clears it at startup.

Run the FastAPI backend (stores runtime SQLite/private audio under `.caresaar_data/`):

```powershell
.\.venv\Scripts\python.exe -m uvicorn caresaar_api.server:app --host 127.0.0.1 --port 8000
```

Run the desktop client shell:

```powershell
.\.venv\Scripts\python.exe -m caresaar.app.shell
```

## Android foundation

The Android home screen opens in English or Hindi. Use **Sign in** to open the account screen, then choose **Create account** if you need a Supabase email/password account. If the project requires email confirmation, open the confirmation link and return to Caresaar to sign in. After sign-in, save the patient profile. The phone uses the backend's patient ID and stores the profile in app-private SQLite for that account. Android secure storage holds the refresh token, which the app exchanges and rotates when it opens. **Sign out** clears the saved sign-in on the device.

Use **Caregiver settings** to register one primary WhatsApp contact. The contact must explicitly agree before you select the consent checkbox. Editing the phone number clears the checkbox so consent is captured for the new number. To withdraw consent, clear the checkbox and save online. The screen shows success after the backend confirms the save.

For account access, configure the backend with `AUTH_MODE=supabase`, `SUPABASE_URL`, and `SUPABASE_PUBLISHABLE_KEY`, then expose it over HTTPS. Supply its public HTTPS origin in `client/assets/backend-url.txt` before building the APK. The file is gitignored and should contain only the origin, such as `https://care.example.com`. The app shows an unavailable state when the origin is absent. Enable email sign-up in Supabase Auth to allow first-time users to register.

For email confirmation links on a phone, set the optional backend `SUPABASE_AUTH_REDIRECT_URL` to the public HTTPS URL of `/api/v1/auth/confirmed`. Add that exact URL under **Supabase → Authentication → URL Configuration → Redirect URLs**, then restart the backend. The default Supabase confirmation template with `{{ .ConfirmationURL }}` carries the redirect in new emails. Without a configured redirect, Supabase uses the project's Site URL. Supabase verifies the link before redirecting to the page, which directs the user to sign in to the app.

From the repository root on Linux, install the Android build extra and build a test APK for an ARM64 phone:

```bash
.venv/bin/python -m pip install -e './client[android]'
.venv/bin/flet build apk client --arch arm64-v8a --python-version 3.12
```

Flet prompts for the Flutter SDK, JDK, and Android SDK on the first build. The APK is written to `client/build/apk/caresaar.apk`. To test on a USB-debugging-enabled phone, run `adb devices`, then `adb install -r client/build/apk/caresaar.apk`. Open **Caresaar** and choose **Sign in**. With a configured backend, sign in, save the profile, and verify that the same profile appears after signing out and back in.

On WSL, Windows `adb.exe` can install the APK on a phone connected to Windows. Use the APK's Windows path from `wslpath -w client/build/apk/caresaar.apk`.

After signing in and saving a profile, open **Record Consultation**. Confirm consent, allow microphone access, and record a short clip. The current Android screen stops at 55 seconds to stay within the backend's 60-second WAV limit. Tap **Upload & Transcribe**, then review and save the text. Leaving the foreground during recording discards the unfinished clip. The device keeps audio in app-private storage and removes the local clip after successful transcription or discard.

To reopen a transcript, choose **Saved transcripts** on the home screen and tap the consultation date. The list includes earlier successfully transcribed and manually saved consultations for the signed-in patient.

Live transcription requires the Google Cloud Speech-to-Text API enabled for the backend project, `GOOGLE_CLOUD_PROJECT_ID`, and `GOOGLE_APPLICATION_CREDENTIALS` pointing to a backend-only credentials file. For local testing, `gcloud auth application-default login` creates an Application Default Credentials file. Set its quota project with `gcloud auth application-default set-quota-project PROJECT_ID` if needed. Use a dedicated service account for shared deployments. The recorder uses Hindi or English based on the app language. **Enter transcript manually** is available when speech-to-text is unavailable.

### Android prescription review handoff

After saving or reopening a transcript, tap **Review Medicines**. The Android shell opens `prescription_review_route(consultation_id)` using the signed-in account's private SQLite database. Tap **Find medicines in transcript** to call the configured LLM, then review the source quotes and approve the schedule when the instructions are clear.

After you tap **Include in schedule**, field warnings update as you type or select a value. The form flags duplicate times, times that do not match the selected daily frequency, and a last day earlier than the start date. Tap **Approve final schedule** when the details are correct.

The approval screen supports fixed daily times and requires the user to review a start date and inclusive last day. It can fill the last day from an explicitly extracted duration once the user enters a start date. After approval and local save, the Android shell registers upcoming occurrences and prepares speech while online. From Home, open **Medicine Reminder** to check the next occurrence and Android permissions. Tapping a due notification opens the local card and plays cached speech when available, with an Android offline voice as the fallback. The scheduling window covers the next two calendar days and refreshes on app launch, resume, and reminder-screen use. The app tries to upload saved actions after a tap and when foregrounded. Use **Sync caregiver alerts** to check for overdue occurrences and refresh provider status.

### Android reminder checkpoint

Enable the development-only reminder screen with a build asset. It starts in a separate profile under `FLET_APP_STORAGE_DATA/reminder-demo/reminders.sqlite3` and uses synthetic English text.

```bash
mkdir -p client/assets
printf 'DEMO\n' > client/assets/reminder-demo.txt
.venv/bin/flet build apk client --arch arm64-v8a --python-version 3.12
adb devices -l
adb install -r client/build/apk/caresaar.apk
```

Omit the `reminder-demo.txt` asset from regular builds. Use a fresh test installation or Android test user for a new run.

1. Open Caresaar. Record the phone model and Android version. Confirm that the screen shows zero active schedules, zero saved occurrences, and no Android alarm.
2. Check notification access. Use **Allow notifications** or **Open notification settings** as needed. **Open exact-alarm settings** offers access on Android 12 and later. When exact access is off, the app displays inexact delivery and Android may deliver late.
3. Review the proposed Asia/Kolkata time and tap **Approve DEMO schedule**. The app saves the schedule and occurrence, then submits the same occurrence to `AlarmManager` twice. Check there is one SQLite occurrence and one matching pending broadcast in `adb shell dumpsys alarm`. Its action is `org.caresaar.reminders.FIRE`.
4. Enable airplane mode and press Home. Record when the single generic Caresaar notification appears. Tap it and confirm that the app opens **DEMO Medicine**, the practice instruction, and the same IST schedule time. The app can show Android's notification post time after returning to the DEMO screen.
5. If background delivery is unavailable, wait until the scheduled time, open Caresaar, and tap **Open due reminder in foreground**. Record the on-screen opening time and the platform limitation.

### Offline voice, snooze and acknowledgement

Use the same DEMO installation and approved occurrence. Install updates with `adb install -r` to preserve the app-private database.

1. While online, tap **Prepare speech online**. Use a development backend with `APP_ENV=development`, `AUTH_MODE=dev_local`, and Google Cloud TTS configured. Supply its HTTPS origin in the build's `backend-url.txt` or enter it when the DEMO screen asks. Wait for **Speech saved for offline playback**.
2. Enable airplane mode. At the due time tap the Android notification, or use **Open due reminder in foreground**. The card attempts automatic playback once for this due time. **Speak again / फिर सुनें** replays it. Android uses a locally installed voice in the patient's language if the clip is missing or cannot play. The card reports the voice source or shows **Voice unavailable**.
3. Tap **Snooze / बाद में याद दिलाएँ**. The DEMO interval is one minute. Close and reopen Caresaar, check the displayed IST time, and open the reminder again when due. Android's inexact delivery and idle throttling can delay the second notification.
4. Tap **Medicine Taken / दवा ले ली** and reopen Caresaar. The acknowledgement time is visible. Each action and its pending sync entry are committed together in SQLite. The pending entries survive restart until a foreground sync succeeds.

### Caregiver alert checkpoint

Use **Set up test caregiver** on an approved DEMO occurrence to register a test recipient on an isolated development backend. The WhatsApp opt-in starts unchecked. Record it only after that caregiver explicitly agrees. Saving a number alone leaves alerts unavailable. A signed-in account with an existing approved routine can use **Sync caregiver alerts** on its home screen.

The phone queues an unconfirmed occurrence in private SQLite after the usual 15-minute grace and two 15-minute retry intervals. A snoozed occurrence uses the new reminder time plus the 15-minute grace. The DEMO evaluates the deadline while open and on reopening or syncing. With a configured backend the DEMO also tries foreground sync at the deadline or on Android resume. Enable airplane mode, let the deadline pass, reconnect and tap **Sync caregiver alert** to retry. The backend checks the authorized patient, active schedule, primary caregiver and recorded opt-in. It reserves one notification attempt before calling Meta. The screen reports missing prerequisites, an uncertain submission, or the latest provider status. Tap sync again to refresh the status. Acknowledging before reconnect suppresses the queued escalation.

Use an approved Meta template describing an unconfirmed reminder, with two body parameters for the reminder label and scheduled time. The backend requires a sender ID, an access token and the template name. Status callbacks require the Meta app secret and a subscribed HTTPS webhook. The integration tests use a test clock, isolated databases and a mocked provider. Android background upload and physical airplane-mode delivery require device verification.

On a phone, check sign-in and medicine review at a large Android font size and with TalkBack. Verify that the English and Hindi screens scroll, controls and errors are announced, and the date and time pickers work with both languages.

## Database migrations

Apply every file in [supabase/migrations](supabase/migrations) in filename order before enabling cloud sync. Authenticated owners and linked caregivers have scoped read access. All writes go through FastAPI. Set `AUTH_MODE=supabase`, `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, and the backend-only `SUPABASE_SECRET_KEY` to enable the mirror. Pending approved schedules and reminder updates are queued in backend SQLite, replayed in foreign-key order, and retried after provider failures. The mirror excludes raw audio and full transcripts. SQLite remains the backend's operational store. Run [the RLS test](supabase/tests/rls.sql) against an empty local PostgreSQL test database after applying [the role fixtures](supabase/tests/bootstrap.sql) and both migrations. GitHub CI also runs this check.

## Known MVP boundaries & pending external verifications

- **Medication data ([RESEARCH.md](RESEARCH.md)):** ABDM needs an official sandbox contract and licensed data. `MEDICINE_SEARCH_PROVIDER=openfda` can return US label candidates and supplies no packaging images. `MEDICINE_SEARCH_PROVIDER=DEMO` provides explicitly labelled development fixtures.
- **WhatsApp Cloud API:** `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_TEMPLATE_NAME`, and `WHATSAPP_WEBHOOK_VERIFY_TOKEN` remain unset in `.env` until Meta WhatsApp Business Cloud API is connected; delivery confirmation relies on Meta webhook callbacks (`/api/v1/webhooks/whatsapp`).
- **Supabase Auth:** Live phone sign-in requires a configured Supabase project and an HTTPS backend. The older `SUPABASE_JWT_SECRET` setting supports legacy HS256 verification when the backend has no Supabase Auth endpoint configured.
- **Mobile hardware/OS delivery:** Physical Android device verification (native microphone capture, `AlarmManager`, notification/exact-alarm permissions, Doze/reboot recovery) is not covered by desktop Python runs.
- **Closed-app operation:** The phone can deliver already-registered alarms. Rolling registration, pending action uploads, and overdue escalation evaluation require an app session. Automatic WorkManager sync, native retry notifications, and a signed-in schedule editing screen remain open work.
