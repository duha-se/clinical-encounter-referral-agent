# Rafiq — React UI

Five screens: new visit (`#/new`), transcript review (`#/transcript`), documentation review (`#/draft`, the default),
referral (`#/referral`) and audit log (`#/audit`), in Arabic, Hebrew and English.

It talks to the Python API in `../api` (FastAPI). The server decides every step: approval, the guardrails, the order of
the steps and the audit log. The buttons that are disabled in the browser are only a preview of those rules; a request
that skips them is refused by the server and the screen shows the server's reason code.

`VITE_USE_DEMO=1` runs the old offline preview instead: in-memory sample data, no server, nothing approved or logged.

## Run the API and the UI together (demo)

Needs Python 3.12, Node.js 20.19+ or 22.12+, and the packages installed once (`pip install -r requirements.txt` in the
repository root, `npm ci` in `frontend/`). Open two terminals.

**Terminal 1: the API** (repository root, PowerShell)

```powershell
$env:RAFIQ_API_SYNTHETIC = "1"                                   # synthetic transcript and note, real services catalog
$env:RAFIQ_AUDIT_DB = "$env:TEMP\rafiq-demo-audit.db"             # optional: keeps data/audit.db untouched
python -m api                                                    # http://127.0.0.1:8000
```

bash: `RAFIQ_API_SYNTHETIC=1 RAFIQ_AUDIT_DB=/tmp/rafiq-demo-audit.db python -m api`

**Terminal 2: the UI**

```powershell
cd frontend
npm run dev                                                      # http://localhost:5173
```

Open <http://localhost:5173/#/new>. The API only accepts browsers from `localhost:5173` and `127.0.0.1:5173`
(`RAFIQ_API_ORIGINS` changes that).

Walk-through: tick the consent and start the demo visit; confirm the low-confidence line (Seg-001); create the draft;
accept or reject the suggestion; approve; open Referral, choose the suggested MRI (or search `MRI knee`, `رنين الركبة`,
`73721`), open the code details, answer Form 17 Yes or No, create the referral; open the audit log (it shows the chain
check).

Optional shared secret: set `RAFIQ_API_TOKEN` for the API and `VITE_API_TOKEN` for the UI (`$env:VITE_API_TOKEN="..."`
before `npm run dev`). It is a local-prototype guard, not a login: anything in `VITE_*` is visible in the browser.

Other variables: `VITE_API_URL` (default `http://127.0.0.1:8000`), `VITE_DOCTOR_ID` (default `D-4173`; a label recorded
in the audit log, not an identity). The API tests: `python -m pytest tests/test_api.py`.

Offline preview, no API: `$env:VITE_USE_DEMO = "1"; npm run dev` (bash: `VITE_USE_DEMO=1 npm run dev`).

## Scripts

```bash
npm run dev     # local preview
npm test        # languages, routes, API client, search, the doctor's referral flow, server refusals, preview tests
npm run build   # type check and production build
```

## What it is not

- Audio is a synthetic demo recording chosen by id on the server. Uploads, playback and the segment-by-segment
  transcript review (warnings, attestation, speaker roles) are not here: that review is the Streamlit page
  `ui/review_screen.py` (Dema's), and the real transcriber only accepts audio that went through it. The API's
  `RAFIQ_API_SYNTHETIC=1` mode skips that step with a synthetic transcript.
- Changing the speaker is not available (no server call for it yet); the control is read-only.
- Encounters live in the API process's memory (a restart forgets them). The audit log is the durable record (SQLite).
- The doctor ID is a label, not a login. There is no authentication beyond the optional shared secret.
- The note schema supports Hebrew and English only; the sample draft is in Hebrew. The Arabic note shown in the
  offline preview is a translated sample.
- Referral codes: only MOH codes exist in the catalog today, all `unverified`. Clalit and hospital codes show
  "Awaiting data". There is no copay or support card: the referral document does not carry values for them yet.
- Search of the services guide matches names and keywords in Arabic, Hebrew and English, the start of a name, and exact
  codes. A word from the middle of a name (`knee`, `mri`) finds nothing: that is how `services_guide` matches.

## How the screens map to the API

| UI action | API call | Orchestrator call |
|---|---|---|
| Start the visit (consent ticked) | `POST /api/visits` | `start(..., consent=True)` |
| Edit or confirm a line | `PATCH /api/visits/{id}/segments/{sid}` | `correct_segment` (discards an existing draft) |
| Create draft | `POST .../note/draft` | `draft_note` |
| Edit a statement, accept or reject a suggestion | `PATCH .../note/statements/{sid}`, `POST .../review` | `edit_statement`, `review_suggestion` |
| Approve | `POST .../note/decision` | `decide_note` (guardrails run here) |
| Suggested services | `GET .../referral/suggestions` | `suggest_referrals` (read-only) |
| Search the guide, pick a service | `GET /api/services/search?q=`, `GET /api/services/{id}` | `manual_search`, `select_service` (read-only) |
| Create referral | `POST .../referral` `{service_id, needs_form17}` | `refer` |
| No referral needed | `POST .../complete` | `complete_without_referral` |
| Audit log | `GET .../audit`, `GET /api/audit/verify` | `AuditLog.events`, `verify_chain` |

The full list, error codes and variables are in `../api/README.md`.

## Layout

```
src/components/ui        Button, Card, Badge
src/components/shell     sidebar, top bar, logo, illustration, page frame
src/features/visit       new demo visit
src/features/transcript  transcript review
src/features/review      documentation review, stepper
src/features/referral    the doctor's referral flow (search, code details, Form 17, result); preview in demo mode
src/features/audit       demo activity log
src/features/visit       the Visit interface (API provider) and the new-visit screen
src/features/demo        in-memory state for the offline preview (VITE_USE_DEMO=1)
src/api                  typed client and response types for ../api
src/navigation           hash navigation
src/domain               types mirroring the schemas, display rules
src/fixtures             synthetic visit
src/i18n                 ar / he / en catalog (TypeScript rejects missing keys)
```

To add a screen: create `src/features/<name>/`, add it to `pages` in `src/navigation`, to `App.tsx`, the
sidebar and the breadcrumbs, and add its text to all three catalogs.

The Arabic wordmark uses Aref Ruqaa (SIL OFL 1.1), bundled from `@fontsource/aref-ruqaa`; its license is in
`public/licenses/`.

Colours and fonts are tokens in `src/styles.css`. Use logical properties (`ms-`, `ps-`, `text-start`) so RTL keeps working.
