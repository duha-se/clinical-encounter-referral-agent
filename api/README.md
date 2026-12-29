# Rafiq API (FastAPI) for the React application

The API connects `frontend/` to the existing Python modules. It does not re-implement them:

| Step | Implemented by (unchanged) |
|---|---|
| Consent, audio validation (10-minute limit), Whisper Turbo, speaker identification, guardrails, review rules, transcript approval | `transcription/` (`ReviewFlow`, `pipeline`, `recorder`, `diarization`, `guardrails`) |
| Hand-off, draft, attribution checks, suggestions, note approval, referral, completion | `core/orchestrator.py` with `documentation_agent.draft_note` |
| Audit trail (hash-chained, append-only) | `core/audit_log.py` |

What the API adds: doctor accounts (email + password, or Continue with Google; see **[AUTH_SETUP.md](AUTH_SETUP.md)**
for email delivery, the Google OAuth client and granting clinical access with `python -m api.admin`), sign-in sessions, encounters (visits without patient identity) and approved documents
(`api/store.py`, SQLite in `data/encounters/rafiq_app.db`, ignored by git), and JSON for the browser (`api/visits.py`).

## Run

```bash
# 1. backend (from the project root; the SpeechBrain environment also identifies speakers)
RAFIQ_AUDIT_DB="$PWD/data/encounters/app_audit.db" \
  .venv-diarization/bin/python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --no-access-log
#    without speaker identification: .venv/bin/python -m uvicorn api.main:app ...

# 2a. development: Vite on http://127.0.0.1:5173, /api forwarded to port 8000
cd frontend && npm install && npm run dev

# 2b. or one origin: build once, then open http://127.0.0.1:8000 (the API serves frontend/dist)
cd frontend && npm run build
```

`.venv-diarization` is described in `transcription/SPEAKER_IDENTIFICATION_SETUP.md`; `RAFIQ_SPEAKER_MODEL_DIR` points to
the model if it lives elsewhere. `RAFIQ_AUDIT_DB` keeps local use out of the tracked `data/audit.db`.

| Variable | Default | Meaning |
|---|---|---|
| `RAFIQ_APP_DB` | `data/encounters/rafiq_app.db` | accounts, encounters (visits), approved documents |
| `RAFIQ_AUDIT_DB` | `data/audit.db` (tracked by git: set this) | audit log |
| `RAFIQ_AUDIO_ROOT` | `data/sample_audio` | encounters are stored in `<root>/encounters/` (ignored by git) |
| `RAFIQ_PUBLIC_URL` | `http://127.0.0.1:8000` | the address doctors open: emailed links and the Google redirect URI |
| `RAFIQ_SMTP_HOST`, `_PORT`, `_SECURITY`, `_USER`, `_PASSWORD`, `RAFIQ_MAIL_FROM` | unset (no email: no registration) | email delivery, see AUTH_SETUP.md |
| `RAFIQ_GOOGLE_CLIENT_ID`, `RAFIQ_GOOGLE_CLIENT_SECRET` | unset (Google button disabled) | Continue with Google, see AUTH_SETUP.md |
| `RAFIQ_CLINICAL_APPROVAL` | unset: not required on localhost, required elsewhere | `required` (also locally) or `off` (localhost only) |
| `RAFIQ_REGISTRATION_CODE` | unset (open sign-up) | when set, creating an account needs this code |
| `RAFIQ_SECURE_COOKIE` | unset | `1` behind HTTPS (automatic when `RAFIQ_PUBLIC_URL` is https) |

Credentials only ever come from the environment. Keep them in a file outside the repository (AUTH_SETUP.md).

## Security

- Accounts: sign-in by email after the address is confirmed (emailed link) or verified by Google; Google ID tokens are
  verified on the server (RS256, issuer, audience, expiry, nonce, PKCE, state); an existing confirmed account is never
  linked to Google automatically. Clinical access follows the server's policy, checked on every clinical route: in
  the local academic version a verified account has it at once; on any other address an administrator must grant it
  (`python -m api.admin approve`), and that can not be switched off. Details: AUTH_SETUP.md.
- Passwords: scrypt with a random salt. 5 wrong passwords lock the account for 5 minutes; attempts are also limited
  per client address. An unknown address gets the same answer as a wrong password.
- Sessions: random token in an HttpOnly, SameSite=Strict cookie; only its SHA-256 is stored; 12 hours.
- Every request that changes something needs the `X-Rafiq-CSRF` header of the session (before sign-in the header
  must still be present, which a cross-site form can not send).
- A doctor sees only their own encounters, recordings and audit events; anything else is 404.
- Consent, the review rules and the approval gates are enforced in Python (`ReviewFlow`, `Orchestrator`), whatever the
  browser sends. The approved transcript and the note can not be changed afterwards.
- Uploads: at most 200 MB, written to a private temp file with a generated name; the format is detected from the
  content and fully validated by `recorder.py` before Whisper. File names from the browser are labels only.
- Sample recordings are served by listed id only (`sample_recordings.discover`), never by a path from the request.
- Input: sizes and formats checked by pydantic; validation errors never echo the input.
- Headers: Content-Security-Policy (`default-src 'self'`, no inline script, no framing), nosniff, no referrer,
  `Cache-Control: no-store` on the API. Run uvicorn with `--no-access-log`; errors are logged by type only.
- The React app renders all model output as text (no `dangerouslySetInnerHTML`).

## Transcript review (conversation view)

The React app shows the transcript as a conversation: consecutive segments of one speaker form a paragraph, under one
player for the whole recording (clicking a sentence seeks there; the sentence being played is highlighted). The
paragraphs are presentation only; segment ids, times, speakers, guardrails and the segmentation are unchanged.

There is no confirmation per sentence or paragraph. Text and speaker changes are saved at once; the clinician decides
individually only what the rules require (open required guardrail items and speakers not yet verified), then gives one
explicit, attested approval of the whole conversation.

| Request | Body | What it does |
|---|---|---|
| `POST …/review/edit` | `segment_id`, `text` | Autosave of the wording (`transcript_segment_edited`). Never a confirmation. |
| `POST …/review/segment_speaker` | `segment_id` or `segment_ids`, `role` | One decision and one audit record per spoken segment. |
| `POST …/review/keep`, `apply`, `fixed`, `dismiss`, `not_speech`, `reset`, `voice_role` | as before | Individual decisions on highlighted items and voices. |
| `POST …/approve-transcript` | `attested`, `version` | Refused while a required item or a speaker is undecided, without `attested`, or (409 `transcript_changed`) when the transcript is no longer the `version` the screen showed. Otherwise every segment is confirmed and the transcript approved in one step; `transcript_review_approved` records `confirmed_by_approval` (the number of segments). If anything fails, no segment stays marked. |
| `POST …/review/save` | `segment_id`, `text`, `verified` | Kept for the Streamlit screen (`save_and_next`, per-segment confirmation, unchanged). |

After the approval the transcript can not be edited (`read_only`). Playing the recording is not recorded and is never
taken as evidence of listening; the attestation is the clinician's statement.

## Encounters without patient identity, and what that does not cover

- A visit starts from **New visit** without registering or choosing a patient. It is known only by a random encounter
  id (`ENC-XXXX-XXXX-XXXX-XXXX`, from 64 random bits). No name, record number, birth year, sex, identification number
  or contact detail is asked for, stored, returned by the API or kept in browser storage (only the interface language
  and whether the sidebar is collapsed are stored there).
- The name of an uploaded file is not kept: only its extension (`recording.m4a`) reaches `metadata.json`.
- Older databases: the legacy `patients` table and `visits.patient_id` are removed on start, in one transaction after
  a backup copy (`rafiq_app.before_patient_removal-*.db`): every visit row is copied into a rebuilt table, the row
  counts of all other tables must stay equal, and the foreign-key and integrity checks must pass, otherwise nothing
  changes. The file is then vacuumed so removed rows do not stay in free pages. The backup still contains the removed
  rows: delete it once the migration is confirmed.
- **This is not anonymisation.** The recording, the transcript and the note contain what was said: a name, an address,
  a date of birth spoken in the conversation stay in the audio and the text. Voices are personal data too. Treat every
  encounter as identifiable health data.
- **Retention:** recordings (original and 16 kHz copy), transcripts and review files stay in
  `<RAFIQ_AUDIO_ROOT>/encounters/<id>/` (ignored by git) until someone deletes them; withdrawing consent stops all use
  but, by the transcription module's design, deletes nothing. There is no automatic retention period or deletion yet.
  A real deployment needs an agreed retention period, deletion after it, encryption at rest and a decision on keeping
  the original audio after the transcript is approved. Use synthetic or simulated conversations only.

## Not available, and reported as such

- **Referral and patient instructions** (`services_guide.referral.build_referral`, Person 3): not in the repository.
  The referral step says so and offers "complete without referral"; nothing is simulated. When the module is added,
  `api/visits.referral_available()` finds it and the step calls `Orchestrator.refer`.
- A visit whose transcription was running when the server stopped is marked failed ("interrupted"); Whisper can not be
  resumed. Everything else survives a restart (review state, consent, approved documents).

## Tests

```bash
.venv/bin/python -m pytest tests/test_api.py tests/test_auth.py   # accounts (real SMTP to a local sink), Google
                                                                   # (local OpenID provider), access, workflow
cd frontend && npm test                                            # React: UI logic and the original prototype

# browser tests: the real app with a local SMTP sink and a local OpenID provider in place of Google
S=/tmp/rafiq_e2e && .venv-diarization/bin/python -m tests.e2e_react.serve_auth --port 8010 \
     --outbox $S/outbox --app-db $S/app.db --audit-db $S/audit.db &
node tests/e2e_react/auth_e2e.mjs --url http://127.0.0.1:8010/ --lang ar --outbox $S/outbox --app-db $S/app.db \
     --python .venv-diarization/bin/python
node tests/e2e_react/e2e.mjs --url http://127.0.0.1:8010/ --sample arabic_synthetic/e2e_knee_01 --lang ar \
     --language ar --correct-from data/sample_audio/arabic_synthetic/e2e_knee_01/reference_utterances.json \
     --outbox $S/outbox --app-db $S/app.db --python .venv-diarization/bin/python
```

`auth_e2e.mjs` covers both sign-in methods; `e2e.mjs` is the real visit in Chrome (real Whisper, speaker
identification, documentation agent). The email limit (10 per client in 15 minutes) means a fresh server for every
two or three `auth_e2e` runs.
