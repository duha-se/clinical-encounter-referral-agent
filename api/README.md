# Rafiq API (FastAPI)

A thin HTTP layer for the React UI in `frontend/`. It calls `core.orchestrator` and nothing else decides anything:
approval, guardrails and state checks stay in the orchestrator and the team modules. The browser only asks.

```
RAFIQ_API_SYNTHETIC=1 python -m api   # 127.0.0.1:8000, synthetic transcript and note, real services catalog
```

| Variable | Meaning |
|---|---|
| `RAFIQ_API_SYNTHETIC=1` | synthetic transcript and note; the services catalog and referral service stay real. The real transcriber refuses audio that did not go through the transcript review, and this API does not run that review yet |
| `RAFIQ_DEMO=1` | use the synthetic demo modules for any module that is missing (as in `app.py`) |
| `RAFIQ_AUDIO_ROOT` | folder of demo audio (default `data/sample_audio`); a visit starts from a file id, never a path |
| `RAFIQ_AUDIT_DB` | audit database (SQLite, default `data/audit.db`) |
| `RAFIQ_API_TOKEN` | optional shared secret: send `X-Rafiq-Token: <value>` or `Authorization: Bearer <value>`. Not a login |
| `RAFIQ_API_ORIGINS` | allowed browser origins, comma separated (default `http://localhost:5173,http://127.0.0.1:5173`) |
| `RAFIQ_API_DOCS=1` | serve `/docs` and `/openapi.json` (off by default) |

Encounters live in memory (a restart forgets them); the audit log is the durable record. Serve on `127.0.0.1` only.

| Endpoint | Orchestrator call |
|---|---|
| `GET /api/health` (open), `GET /api/demo-audio` | none |
| `POST /api/visits` `{audio_id, consent, recorded_by}` | `start` |
| `GET /api/visits/{id}`, `GET /api/visits/{id}/transcript` | none |
| `PATCH /api/visits/{id}/segments/{sid}` | `correct_segment` |
| `POST /api/visits/{id}/note/draft` | `draft_note` |
| `PATCH /api/visits/{id}/note/statements/{sid}` | `edit_statement` |
| `POST /api/visits/{id}/note/statements/{sid}/review` | `review_suggestion` |
| `POST /api/visits/{id}/note/decision` | `decide_note` |
| `GET /api/visits/{id}/referral/suggestions` | `suggest_referrals` (read-only, approved note only) |
| `GET /api/services/search?q=` (2 to 80 characters) | `manual_search`: names, keywords, typos and exact codes (read-only) |
| `GET /api/services/{service_id}` | `select_service`: the catalog entry with its codes (read-only) |
| `POST /api/visits/{id}/referral` `{service_id, needs_form17, decided_by}` | `refer` |
| `POST /api/visits/{id}/complete` | `complete_without_referral` |
| `GET /api/visits/{id}/audit`, `GET /api/audit/verify` | `AuditLog.events`, `verify_chain` |

Errors are always `{"error": <code>, "reasons": [<code>, ...]}`: codes only, never patient text.
409 wrong state, 400 invalid request, 404 unknown id, 422 a guardrail or module refused (or a malformed body),
502 a module failed, 503 audit log unavailable or store full, 401 token missing or wrong.
`decided_by` is a label, not an identity: the project has no accounts.

## Services search and referral extras

`GET /api/services/search?q=` returns `matches`, `candidates` and `excluded`; each result also has `code`
(not under `excluded`), `name_ar`, `name_en`, `name_he`, `score` and `name_ar_source`. See
`services_guide/README.md`. The encounter carries `referral_extras` (not part of the referral schema):
see `docs/SCHEMA_PROPOSAL_RAG.md`.
