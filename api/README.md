# Rafiq API (FastAPI) for the React application

The API connects `frontend/` to the existing Python modules. It does not re-implement them:

| Step | Implemented by (unchanged) |
|---|---|
| Consent, audio validation (10-minute limit), Whisper Turbo, speaker identification, guardrails, review rules, transcript approval | `transcription/` (`ReviewFlow`, `pipeline`, `recorder`, `diarization`, `guardrails`) |
| Hand-off, draft, attribution checks, suggestions, note approval, referral, completion | `core/orchestrator.py` with `documentation_agent.draft_note` |
| Audit trail (hash-chained, append-only) | `core/audit_log.py` |

What the API adds: doctor accounts, sign-in sessions, patients, visit history and approved documents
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
| `RAFIQ_APP_DB` | `data/encounters/rafiq_app.db` | accounts, patients, visits, approved documents |
| `RAFIQ_AUDIT_DB` | `data/audit.db` (tracked by git: set this) | audit log |
| `RAFIQ_AUDIO_ROOT` | `data/sample_audio` | encounters are stored in `<root>/encounters/` (ignored by git) |
| `RAFIQ_REGISTRATION_CODE` | unset (open sign-up) | when set, creating an account needs this code |
| `RAFIQ_SECURE_COOKIE` | unset | `1` behind HTTPS |

## Security

- Passwords: scrypt with a random salt. 5 wrong passwords lock the account for 5 minutes; attempts are also limited
  per client address. An unknown name gets the same answer as a wrong password.
- Sessions: random token in an HttpOnly, SameSite=Strict cookie; only its SHA-256 is stored; 12 hours.
- Every request that changes something needs the `X-Rafiq-CSRF` header of the session.
- A doctor sees only their own patients, visits, recordings and audit events; anything else is 404.
- Consent, the review rules and the approval gates are enforced in Python (`ReviewFlow`, `Orchestrator`), whatever the
  browser sends. The approved transcript and the note can not be changed afterwards.
- Uploads: at most 200 MB, written to a private temp file with a generated name; the format is detected from the
  content and fully validated by `recorder.py` before Whisper. File names from the browser are labels only.
- Sample recordings are served by listed id only (`sample_recordings.discover`), never by a path from the request.
- Input: sizes and formats checked by pydantic; patient names may not contain markup characters; patient search is a
  POST so names never appear in URLs; validation errors never echo the input.
- Headers: Content-Security-Policy (`default-src 'self'`, no inline script, no framing), nosniff, no referrer,
  `Cache-Control: no-store` on the API. Run uvicorn with `--no-access-log`; errors are logged by type only.
- The React app renders all model output as text (no `dangerouslySetInnerHTML`).

## Not available, and reported as such

- **Referral and patient instructions** (`services_guide.referral.build_referral`, Person 3): not in the repository.
  The referral step says so and offers "complete without referral"; nothing is simulated. When the module is added,
  `api/visits.referral_available()` finds it and the step calls `Orchestrator.refer`.
- A visit whose transcription was running when the server stopped is marked failed ("interrupted"); Whisper can not be
  resumed. Everything else survives a restart (review state, consent, approved documents).

## Tests

```bash
.venv/bin/python -m pytest tests/test_api.py          # accounts, access, CSRF, input, workflow with real modules
cd frontend && npm test                               # React: UI logic and the original prototype
node tests/e2e_react/e2e.mjs --url http://127.0.0.1:8000/ --sample arabic_synthetic/e2e_knee_01 --lang ar \
     --language ar --correct-from data/sample_audio/arabic_synthetic/e2e_knee_01/reference_utterances.json
```

The last one is the real end-to-end run in Chrome (real Whisper, speaker identification, documentation agent).
