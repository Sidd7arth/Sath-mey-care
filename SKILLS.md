# SKILLS.md — Codex Implementation Playbooks

This document is the project-specific skill index and set of repeatable workflows for Codex and human developers. It is not a replacement for official Android, Google Cloud, Supabase, or Meta documentation. Before implementing provider-specific behavior, verify the current official API, SDK, permission, quota, and policy requirements.

Read `AGENTS.md`, `PRD.md`, and `ARCHITECTURE.md` before using these playbooks.

## 1. How to use this file

- Choose the skill matching the next task.
- Give Codex one skill/task at a time.
- Ask Codex to inspect the current repository and identify existing implementations before editing.
- Require an implementation plan for broad tasks.
- Define the acceptance criteria before coding.
- Run tests/builds and report the actual result.
- Do not move to the next skill while the current critical path is broken.

Each skill describes: purpose, inputs, workflow, expected outputs, validation, and common failure modes.

## 2. Skill index

| Skill ID | Skill | When to use | Priority |
|---|---|---|---|
| SK-01 | Repository reconnaissance and planning | Start of project or before major change | P0 |
| SK-02 | Android app foundation and accessible UI | App shell/navigation/screens | P0 |
| SK-03 | Explicit audio recording and upload | Consultation capture | P0 |
| SK-04 | Google STT integration | Transcription | P0 |
| SK-05 | LLM extraction and medical safety validation | Transcript to structured data | P0 |
| SK-06 | Medication enrichment and image matching | Medicine detail/image retrieval | P0 |
| SK-07 | Human confirmation and auditability | Prescription review/approval | P0 |
| SK-08 | Local scheduling and background execution | Offline reminder engine | P0 |
| SK-09 | Google TTS and visual reminder experience | Spoken/visual reminders | P0 |
| SK-10 | Acknowledgement, retry, and escalation | Reminder lifecycle | P0 |
| SK-11 | WhatsApp caregiver notifications | Family alerts | P0 |
| SK-12 | Offline synchronization and data consistency | SQLite/Supabase synchronization | P0 |
| SK-13 | Security, privacy, and consent review | Before release and after sensitive changes | P0 |
| SK-14 | QA, physical-device testing, and release | Integration/release | P0 |
| SK-15 | Daily briefing and expanded caregiver features | Post-MVP enhancements | P1 |

## 3. Shared implementation protocol

For every skill, Codex must:

1. Read `AGENTS.md`, `PRD.md`, and relevant sections of `ARCHITECTURE.md`.
2. Inspect the actual repository and current git diff.
3. Identify dependencies, permissions, credentials, and external assumptions.
4. State the smallest implementation slice and acceptance tests.
5. Implement without changing locked architecture unless an ADR is proposed.
6. Run relevant format/lint/build/unit/integration checks.
7. Report changed files, commands run, pass/fail results, untested device/provider requirements, and known limitations.

Do not claim tests passed if they were not run. Do not hide compile failures under unrelated changes.

## 4. Detailed skill playbooks

### SK-01 — Repository reconnaissance and planning

**Purpose:** Understand the starting point and prevent unnecessary rewrites.

**Workflow:**
1. Inspect folders, README, manifests, Gradle files, package files, environment examples, and git status.
2. Detect installed Python, the client and backend packages, and any device available for reminder checks.
3. Identify existing screens, routes, tables, migrations, tests, and integrations.
4. Compare existing implementation to the PRD; classify as implemented, partial, missing, or broken.
5. Produce a phased plan with dependencies, risks, and verification steps.
6. Do not create duplicate projects if one already exists.

**Outputs:** Repository map, prerequisite report, implementation checklist, and first vertical slice.

**Validation:** The Python client imports and the backend skeleton can run before feature work proceeds.

### SK-02 — Android foundation and accessible UI

**Purpose:** Build the native Android patient experience.

**Workflow:**
1. Establish the Python client package `client/caresaar` and the FastAPI app package `backend/caresaar_api`.
2. Set up navigation and theme.
3. Create profile, home, recording, transcript, prescription review, medicines, reminder, and caregiver settings screens.
4. Use reusable components and typed UI state.
5. Use repositories and use cases; do not put data or business logic in UI modules.
6. Implement loading, empty, success, denied-permission, and error states.
7. Use large fonts, high contrast, large tap targets, plain language, and content descriptions.
8. Add Hindi/English string resources where in MVP scope.

**Outputs:** Buildable app shell with real navigation and accessible screen foundations.

**Validation:** Build and launch on a physical Android device; navigate all screens without crashes.

**Avoid:** Static UI that implies a feature works when no backend/local behavior exists; tiny controls; unlabelled icons.

### SK-03 — Explicit audio recording and upload

**Purpose:** Capture a doctor-patient conversation only when the user explicitly requests it.

**Workflow:**
1. Request microphone permission at the point of use.
2. Show a consent reminder and visible recording state.
3. Start and stop capture from a foreground screen.
4. Store the completed file in app-private storage.
5. Handle interruption, low storage, recorder initialization failure, and cancellation.
6. Validate duration, size, format, and content type before upload.
7. Upload to authenticated backend using a bounded request or resumable strategy if needed.
8. Persist upload/processing state and allow retry without duplicate consultation creation.
9. Apply configured audio retention/deletion behavior.

**Outputs:** Recording file, metadata, upload status, consultation ID.

**Validation:** Record actual speech on a physical device, stop, upload, and verify backend receipt. Check that the app does not record when closed or without explicit activation.

**Avoid:** Background microphone capture, logging raw audio, putting provider credentials in Android, silently submitting partial recordings.

### SK-04 — Google Speech-to-Text integration

**Purpose:** Convert recorded Hindi/English audio to text.

**Workflow:**
1. Read current Google Cloud STT documentation for supported languages, audio encodings, request length/size limits, quotas, and sync/async options.
2. Implement a backend provider adapter.
3. Configure language hints/recognition settings appropriately; test `hi-IN` and `en-IN` with real samples.
4. For MVP, implement the shortest supported synchronous path first.
5. Add an asynchronous Cloud Storage/batch path for longer audio only after the synchronous path is stable.
6. Normalize response into the project's transcription result model.
7. Persist status and transcript; return safe errors.
8. Add transcript review/edit support before LLM extraction.

**Outputs:** Transcript text, detected/selected language, timestamps/metadata where available, status, provider diagnostics without raw sensitive data.

**Validation:** Test a clear Hindi recording, an English recording, and at least one mixed-language sample. Document recognition limitations. Verify no mocked transcript is represented as a live result.

**Avoid:** Guessing missing words/medicine names in the backend; assuming support for two languages guarantees correct code-switching; storing service-account keys in Android.

### SK-05 — LLM extraction and medical safety validation

**Purpose:** Convert an editable transcript into structured candidate instructions.

**Workflow:**
1. Define/version a strict JSON schema.
2. Prompt the LLM to extract only information present in the transcript.
3. Request source quotations for each medication and important instruction.
4. Represent unknown/ambiguous fields explicitly.
5. Validate types/enums/ranges and reject malformed output.
6. Add deterministic rules that prevent unknown fields from becoming active schedules.
7. Store extraction version/provider/model metadata and processing status.
8. Keep candidate extraction separate from confirmed prescription records.
9. Add tests for noisy transcripts, ambiguous names, missing strength, conflicting times, and no medication mentioned.

**Outputs:** Validated candidate extraction with review flags and source quotes.

**Validation:** Test the LLM adapter using real configured credentials and schema/unit tests. Confirm that unclear dosage/frequency/duration remain unresolved.

**Avoid:** Diagnostic conclusions, dosage calculations, inferred duration, auto-confirmation, or turning model confidence into a clinical safety guarantee.

### SK-06 — Medication enrichment and image matching

**Purpose:** Find relevant medication information and a matching product/packaging image.

**Workflow:**
1. Define the medication search provider interface.
2. Search with exact extracted name and available strength/formulation.
3. Normalize results into candidate name, brand/generic, strength, dosage form, source, source URL, retrieval time, image URL, and match status.
4. Rank only using explicit text attributes and reputable source data.
5. Treat image as a visual aid, never sole identity evidence.
6. Show source and uncertainty in UI.
7. Cache/store only if provider terms permit; otherwise handle remote URL failures.
8. Return `UNAVAILABLE` or `CANDIDATE` when there is no reliable match.
9. Provide a clearly labelled demo catalogue only for development/demo fallback.

**Outputs:** One or more source-labelled medicine candidates or explicit no-result state.

**Validation:** Test same-name different-strength items, tablet versus syrup, brand/generic variants, missing images, broken URLs, and no-result searches.

**Avoid:** Random Google image substitution, claiming clinical verification, scraping sources against their terms, identifying by colour/shape alone.

### SK-07 — Human confirmation and auditability

**Purpose:** Separate AI suggestions from active patient schedules.

**Workflow:**
1. Display extracted content and original source quotations.
2. Highlight uncertain/missing fields.
3. Permit edit, confirm, or reject per medication.
4. Require human confirmation for all schedule-defining fields.
5. Record actor and timestamp.
6. Persist a prescription/schedule version.
7. Create audit event for changes.
8. Schedule only confirmed and valid records.

**Outputs:** Confirmed prescription and schedule, or a needs-review/rejected state.

**Validation:** Assert that draft/unconfirmed medication cannot create an active alarm. Assert edit/confirmation is auditable.

**Avoid:** Defaulting a missing time/dose to a convenient value or allowing an LLM response to activate a schedule automatically.

### SK-08 — Local scheduling and background execution

**Purpose:** Execute approved reminders locally, including when the app is not open or network is unavailable.

**Workflow:**
1. Persist confirmed schedules and reminder occurrences in app-private SQLite.
2. Check notification and exact-alarm permissions using current Android requirements.
3. Register unique/idempotent alarms.
4. Use BroadcastReceiver only for short delivery work.
5. Check the occurrence in SQLite before posting a notification.
6. Use WorkManager for deferred network sync/retry, not precise timing.
7. Handle reschedule/cancel when schedule changes.
8. Restore after reboot/app update where permitted.
9. Handle timezone and clock changes.
10. Test app process death, force-stop behavior, screen-off, Doze/battery restrictions, reboot, and permission revocation on a physical device.

**Outputs:** Alarm registration state, reminder event, notification, and diagnostics.

**Validation:** A real scheduled reminder fires on the target physical device with the app backgrounded and required permissions granted.

**Avoid:** Infinite polling/timer loops, permanent always-on AI process, network dependency at due time, duplicate alarm registration, false guarantees about OEM/OS delivery.

### SK-09 — Google TTS and visual reminder experience

**Purpose:** Present reminder details clearly and speak them in the chosen language.

**Workflow:**
1. Build announcement text only from confirmed instructions.
2. Backend synthesizes audio using Google TTS.
3. Store audio metadata with schedule version and phrase hash.
4. App downloads and caches audio before due time where possible.
5. Reminder screen displays medicine image, text name, strength/form, time, and confirmed instruction.
6. Play cached audio; use documented Android TTS fallback if unavailable.
7. Handle audio focus, output routing, playback error, and resource release.
8. Localize announcement/UI for Hindi and English.

**Outputs:** Accessible reminder screen and cached audio asset.

**Validation:** Trigger an actual reminder, verify correct image/details, hear spoken output, and confirm offline cached playback.

**Avoid:** TTS-generated medical advice, image substitution, requiring a cloud fetch at the exact due time.

### SK-10 — Acknowledgement, retry, and escalation state machine

**Purpose:** Track patient-reported acknowledgement and determine when the caregiver should be alerted.

**Workflow:**
1. Create a reminder occurrence with stable ID and due time.
2. Default to `PENDING`.
3. `Medicine Taken` action transitions to `ACKNOWLEDGED` and records time.
4. `Snooze` action records snooze time and creates/updates the next reminder according to a defined policy.
5. Retry policy issues configured reminders.
6. After retry/grace criteria, transition to `UNCONFIRMED`.
7. Submit one eligible escalation event with idempotency key.
8. Do not escalate acknowledged/cancelled events.

**Outputs:** Reminder event state history, retry count, escalation eligibility.

**Validation:** Unit tests for valid/invalid transitions, duplicate taps, duplicate workers, snooze, acknowledgement during retry, offline acknowledgement, and timezone boundaries.

**Avoid:** Calling `UNCONFIRMED` a proven missed dose; sending duplicate messages; treating snooze as acknowledgement.

### SK-11 — WhatsApp caregiver notifications

**Purpose:** Notify the configured primary family caregiver after escalation criteria are met.

**Workflow:**
1. Verify current Meta WhatsApp Cloud API setup, API version, phone number ID, template requirements, allowed recipient/test setup, and webhook rules.
2. Store access token in backend secrets only.
3. Register/validate caregiver E.164 phone number and consent/configuration.
4. Create an approved template with variables for task and time.
5. Backend checks event state, escalation eligibility, and idempotency.
6. Send template request.
7. Store request/provider response and message ID.
8. Process provider status callbacks if configured.
9. Distinguish submitted, sent, delivered, read, and failed states according to evidence actually available.

**Outputs:** Notification attempt and provider status record.

**Validation:** Send to a configured test recipient and verify actual message arrival. Test invalid token, rejected template, invalid number, timeout, retry, and duplicate event.

**Avoid:** Token in Android, unapproved free-form messaging assumptions, fake delivery status, messages claiming medication was definitely not taken.

### SK-12 — Offline synchronization and consistency

**Purpose:** Preserve local actions and reconcile them with cloud records.

**Workflow:**
1. Use app-private SQLite as the local execution store.
2. Write local action and outbox operation in one database transaction.
3. Use stable event/operation IDs and version numbers.
4. Sync via WorkManager when connectivity is available.
5. Backend operations are idempotent.
6. Resolve event acknowledgement so an older cloud pending state cannot overwrite a local acknowledgement.
7. Surface conflicts for schedule edits rather than silently merging incompatible medical instructions.
8. Retain failed outbox items with diagnostic state and bounded retries.

**Outputs:** Consistent local/cloud state and sync diagnostics.

**Validation:** Acknowledge offline, restart app, reconnect, and confirm that the acknowledgement is synchronized once.

**Avoid:** Last-write-wins for every medical field, losing local acknowledgement, duplicate schedule creation.

### SK-13 — Security, privacy, and consent review

**Purpose:** Review handling of sensitive audio, transcripts, medication information, patient identities, and caregiver phone numbers.

**Checklist:**
- [ ] Recording is explicit, foreground, visible, and stoppable.
- [ ] Consent reminder exists for conversation participants.
- [ ] Raw audio stored privately and retention/deletion is documented.
- [ ] HTTPS used for network traffic.
- [ ] External credentials are backend-only.
- [ ] `.env` and service-account files are gitignored.
- [ ] Supabase RLS enabled and tested.
- [ ] Patient/caregiver relationship authorization is enforced.
- [ ] Upload file size/type/duration limits exist.
- [ ] Logs redact transcripts, audio, phone numbers, and secrets.
- [ ] Error messages do not leak provider payloads or secrets.
- [ ] Audit trail exists for prescription confirmation and schedule edits.
- [ ] No sensitive test data is used without authorization.

**Outputs:** Security review notes, identified risks, and remediation tasks.

### SK-14 — QA, physical-device testing, and release

**Purpose:** Verify the complete app before the hackathon demo/release.

**Workflow:**
1. Build backend and Android from a clean checkout.
2. Run unit and integration tests.
3. Install app on target physical device.
4. Verify permissions and real recording.
5. Verify live STT and extraction.
6. Verify prescription confirmation.
7. Verify image retrieval/fallback.
8. Verify local reminder with app backgrounded/closed, screen off, and network disabled.
9. Verify reboot recovery where supported.
10. Verify audio playback and acknowledgement.
11. Verify WhatsApp send to test recipient.
12. Inspect APK and repository for secret leakage.
13. Generate APK and provide its exact output path.
14. Write reproducible setup and demo instructions.

**Outputs:** Build artifact, test report, known limitations, and demo script.

**Avoid:** Declaring production readiness after a single demo; hiding failed tests; adding new features during release preparation.

### SK-15 — Post-MVP enhancements

Only start after all P0 requirements pass.

Potential work:
- Morning briefing generated from confirmed local schedule data.
- Multiple caregivers and secondary escalation.
- Family web dashboard.
- Voice acknowledgement with explicit confirmation safeguards.
- Additional Indian languages.
- Alexa/smart-speaker integration.
- Broader medication catalogue and pharmacy/hospital integrations.

Do not make this work block the hackathon MVP.

## 5. Recommended Codex phase prompts

Use these prompts individually. Do not submit them as one massive request.

### Prompt A — Audit and plan

```text
Read AGENTS.md, PRD.md, ARCHITECTURE.md, and SKILLS.md. Inspect the current repository, git status, Python environment, existing tests, and any existing implementation. Do not overwrite working code. Produce a gap analysis against the P0 requirements and a phased plan for the smallest end-to-end vertical slice. Identify required credentials and device tests. Do not implement yet.
```

### Prompt B — Foundation

```text
Implement only the project foundation from the approved plan: Python client package `client/caresaar`, FastAPI backend in `backend/caresaar_api`, environment examples, health endpoint, typed API client/models, basic navigation, Supabase migration setup, and documentation skeleton. Keep secrets out of the client. Run the Python client checks and the backend; fix failures before stopping. Report exact commands and results.
```

### Prompt C — Recording and STT

```text
Implement SK-03 and SK-04 only. Add explicit foreground recording with visible status and stop control, private local audio storage, secure upload, backend Google Cloud STT adapter for Hindi/English, transcript persistence and review/edit UI. Validate audio limits against current official Google documentation. Do not fabricate transcript results. Add failure states and tests. Verify with a real recording if credentials/device are available; otherwise state precisely what remains unverified.
```

### Prompt D — Extraction and review

```text
Implement SK-05 and SK-07 only. Define versioned structured extraction schema, configurable LLM adapter, source quotations, confidence/uncertainty and missing-field handling, backend validation, and prescription review/edit/confirm/reject UI. No unconfirmed medication may create a schedule. Add tests for ambiguous/missing instructions and malformed LLM output.
```

### Prompt E — Medicine enrichment

```text
Implement SK-06 only. Add provider interface for medicine information and image candidate retrieval. Match by text attributes including name, strength, and formulation; include source metadata and explicit match state. Do not identify medicine by image alone or substitute unrelated imagery. Implement unavailable and clearly labelled demo states. Add matching tests.
```

### Prompt F — Local reminder engine

```text
Implement SK-08, SK-10, and SK-12 only. Use SQLite persistence, stable reminder IDs, AlarmManager scheduling, BroadcastReceiver delivery, WorkManager synchronization, acknowledgement/snooze state machine, reboot recovery where permitted, idempotency, and outbox retries. Check current Android permission/target SDK requirements. Test on a physical device and report limitations such as exact-alarm permission and force-stop behavior.
```

### Prompt G — TTS and reminder screen

```text
Implement SK-09 only. Add backend Google Cloud TTS adapter, audio caching/versioning, local playback, Android TTS fallback, accessible medicine reminder screen, correct medicine image/details, Medicine Taken and Snooze actions. Reminder content must come only from confirmed data. Test cached offline playback on a physical device.
```

### Prompt H — WhatsApp escalation

```text
Implement SK-11 only. Add backend Meta WhatsApp Cloud API adapter, approved template configuration, caregiver number validation, consent/config checks, escalation idempotency, safe logging, and status handling. Send an actual test message only if valid credentials/template/recipient are configured. Never report accepted API request as delivered unless a provider status confirms delivery.
```

### Prompt I — Full QA and release

```text
Run SK-13 and SK-14. Audit privacy/security, build from a clean state, run tests, inspect Android permissions and background behavior on a physical device, exercise the full real journey, verify WhatsApp test delivery, and check for secrets in the repository/APK. Fix release-blocking issues. Produce a concise QA report, exact APK path, setup instructions, demo script, and honest list of unverified limitations. Do not add new features.
```

## 6. Suggested development commands

Commands vary by generated project and package manager. Inspect actual manifests before assuming these scripts exist.

### Backend (Python)

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
python -m uvicorn caresaar_api.server:app --reload
python -m pytest
```

### Client (Python)

```powershell
cd client
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
python -m pytest
```

Add `pyproject.toml` in Foundation before expecting these install commands to succeed.

## 7. MVP priority rule

When time is limited, implement in this order:

1. Python client skeleton + backend health check.
2. Real recording + Google STT transcript.
3. LLM extraction + schema validation + human confirmation.
4. Medicine enrichment with honest source/fallback behavior.
5. SQLite schedules, local alarms, and acknowledgement.
6. Visual reminder + cached TTS.
7. WhatsApp escalation.
8. Offline sync, reboot recovery, security checks, release.

Defer Alexa, caregiver dashboard, multiple caregivers, analytics, voice acknowledgement, and additional languages until the complete P0 flow is working.

## 8. Skill completion report template

At the end of each skill, report:

```text
Skill completed:
Files changed:
Behavior implemented:
Tests/commands run:
Actual results:
Physical-device/provider checks completed:
Credentials or setup still required:
Known limitations:
Next recommended skill:
```
