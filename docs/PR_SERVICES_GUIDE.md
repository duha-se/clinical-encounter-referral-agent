# Services Guide on main: from service search to a stored referral (schema v1.2)

Branch: `feature/services-guide-on-main`, from `main` (7b852bd).

> فوّضت ضحى الـ schema والدمج

After the note is approved, the doctor searches the 12 curated services and the Ministry of Health price list, picks
a code, answers the Form 17 question and creates the referral. It is stored with the visit and written to the audit
log. Nothing is chosen for the doctor, and there is no default Form 17 answer.

## Commits (each can be reviewed or rejected alone, except where noted)

| Commit | What | Depends on |
| --- | --- | --- |
| `3bc1e5e` transcription: guard Unix-only `import resource` | cherry-pick of 3db706d; without it 16 test files of `main` can not be imported on Windows | |
| `492ca8f` services_guide: bring referral agent and MoH RAG onto main | copied by path from `feature/rag-codes` (2770bf5) | |
| `75180c7` api: services search endpoint | `GET /api/services/search`, `GET /api/services/{id}` | 492ca8f |
| `e562f19` frontend: service code search, Form 17 tariffs | the panel | 75180c7 |
| `c282c42` schema: referral v1.2 | | |
| `5c9892e` core: ModuleRefusal and v1.2 demo module | also the new `refer()` arguments | c282c42 |
| `a78c9b1` services_guide: referral builder | `referral.py`, `ui/referral_screen.py`, demo script, refusal texts | the two above |
| `a56f27c` api+ui: persist selected service code | optional body of `POST /referral` | a78c9b1 |
| `1e7abec` tests: newest referral version from the enum | belongs with c282c42 | c282c42 |
| services_guide: ignore the note agent's opening words | plan search only | 492ca8f |
| api+ui: suggestions from the approved plan | the endpoint and the section above the search | a56f27c |
| docs | this text | |

## Suggestions from the plan

`GET /api/visits/{visit_id}/referral/suggestions` (`api/referral_suggestions.py`) reads the approved plan. The panel
shows it above the manual search.

- Per doctor statement of the plan: `statement_id`, `text` (as approved, in the note's language), `said` (the
  transcript sentences it cites), up to 5 `candidates` (`id`, `code`, three names, `score`, `name_ar_source`,
  `matched_term`, empty when only the meaning is similar) and `needs_review` (a service that says the opposite:
  negation, contrast; no code, a `reason_code`, not selectable).
- Nothing is chosen. A press is the same as picking a search result: Form 17 question, then "Prepare referral".
- Same `doctor` dependency and visit ownership as the other visit routes (another doctor's visit: 404). An
  unapproved note: `409 note_not_approved`. Nothing is written to the audit log, like the other read routes.
- Without the price list: the 12 curated services only.

The documentation agent currently writes only two orders (knee MRI, knee X-ray), in English or Hebrew, so those are
what a drafted note suggests; a statement the doctor rewords reaches the whole price list. Its opening words
("Clinician requests", "הרופא מבקש") hid every price-list candidate and are now ignored by the plan search; the
evaluation numbers of `services_guide/evaluate.py` did not change.

## Referral schema v1.2 (Duha)

Every v1.1 document stays valid (`tests/test_referral_schema_compat.py`). Changes against v1.1:

| Field | v1.1 | v1.2 |
| --- | --- | --- |
| `schema_version` | `"1.1"` | `"1.1"` or `"1.2"` |
| `copay.exempt` | boolean | boolean or `null` (unknown) |
| `service.locations[].languages` | required, 1 to 3 | optional; may be `[]` or `null` |
| `service.codes[].verification_status` | | optional: `verified`, `unverified`, `illustrative` |
| `service.name_ar_source` | | optional string, such as `team_manual` or `machine_unreviewed` |
| `next_step` | | optional: `secretary` or `referral_ready` |
| `tariffs` | | optional object with exactly `price_A`, `price_B`, `price_C`: whole shekels ≥ 0 or `null` |

`feature/rag-codes` had only `"1.2"` and no `tariffs` or `name_ar_source`; this branch differs on both. A consumer
that read `languages` as a list must now accept a missing or `null` value.

What `build_referral` writes: location `عند السكرتيرة` with `[]`, `copay.amount` and `exempt` both `null`,
`support: []`, and `tariffs` only when Form 17 is needed and the price list holds the code. Tariffs are copied from
the file and nothing is computed from them.

## `POST /api/visits/{id}/referral`

```
{"service_code": "71550", "needs_form17": true}     # optional body
```

- A code in neither the curated catalog nor the loaded price list: `422 unknown_service_code`.
- `needs_form17` must be a JSON boolean, else `422 invalid_input`.
- Without a body the request works as before, up to the module: the real module answers `ok: false` with "answer
  whether Form 17 is needed", because there is no default. So a body is needed to create a referral.
- One service per referral.
- On success the audit log gets `referral_created` (actor: the doctor) and `service_selected` with the code and the
  answer. A refusal by the module is logged as `module_refused`.

The search endpoints need the same signed-in doctor with clinical access (`doctor` in `api/main.py`).

## Lines changed in existing files

Dema's:

| File | Change |
| --- | --- |
| `api/main.py` | imports `services_router`, `suggestions_router` and `StrictBool`; new `ReferralBody` class; `refer` route takes the optional body; two `app.include_router(...)` lines |
| `api/visits.py` | `Visits.refer` only: optional `service_code` and `needs_form17`, the code check, the `service_selected` audit record |
| `frontend/src/app/visit/ReferralPanel.tsx` | suggestions from the plan, search, selection, Form 17, "Prepare referral" (moved here from the bottom row), code, tariffs and next step of the stored referral; no currency sign when the copay is unknown |
| `frontend/src/app/text.ts` | 29 new keys in three languages, one error text, two audit event names |
| `tests/e2e_react/e2e.mjs` | one assertion: it expected the referral module to be missing |

Duha's and the team's:

| File | Change |
| --- | --- |
| `schemas/referral.schema.json` | the table above |
| `core/orchestrator.py` | `ModuleRefusal`; `refer(enc, decided_by=None, *, service_id=None, needs_form17=None)`; states and approval rules unchanged |
| `core/demo_modules.py` | referral version 1.2 |
| `core/demo_flow.py` | the scripted demo's last step is now refused on purpose: the doctor chooses the service |
| `scripts/evaluate_e2e.py` | uses the real referral module for timing |
| `i18n/ar.json`, `he.json`, `en.json` | refusal reasons, strings of the Streamlit referral screen, one demo step |
| `tests/fixtures.py`, `test_demo_flow.py`, `test_documentation_handoff.py` | version and demo behaviour |
| `transcription/benchmark_models.py`, `latency_benchmark.py` | the `import resource` guard |
| `requirements.txt` | `httpx`, `transformers` |

Note schema, transcript schema, the state machine, `api/security.py` and `api/store.py` are unchanged.
`api/README.md` still says the referral module is not in the repository.

## The price-list CSV

Decided: `services_guide/data/moh_services_ar.csv` (2,319 services, 616 KB) is committed. It is the Ministry of
Health's public price list, effective 1 December 2026, with **machine-translated** Arabic names that are not medically
reviewed. Everything else under `services_guide/data/` stays out of git. See `services_guide/MOH_DATA.md`.

All curated codes are `unverified` in `services.db` and all 2,319 Arabic names of the current file are
`machine_unreviewed`. The screen marks the machine names; it does not show the code verification status.

## How to run

```
pip install -r requirements.txt
# the price list is in the repository (services_guide/data/moh_services_ar.csv)
python -m services_guide.moh_catalog   # report on the file
python -m services_guide.moh_index     # once: downloads multilingual-e5-small, builds the cache (about 5 minutes on a CPU)
cd frontend && npm install && npm run build && cd ..
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

- Keep `--no-access-log`: the search text is part of the URL.
- With the CSV but no cache, word search answers and the first search builds the vectors in the background, which
  uses the CPU for minutes. `RAFIQ_RAG_SEMANTIC=0` turns the embeddings off.

## Tests (Windows)

| | `main` + the guard | this branch |
| --- | --- | --- |
| pytest | 1134 passed, 10 failed, 220 skipped | 1621 passed, the same 10 failed, 220 skipped |
| vitest | 34 passed, 8 failed | 43 passed, the same 8 failed |
| typecheck and build | not run | pass |
| `tests/e2e_react/auth_e2e.mjs --lang ar` | not run | 35/35 |

- The 10 pytest failures are Windows-only: symlink rights (WinError 1314), file modes, an open `audit.db`
  (WinError 32).
- The 8 vitest failures are in `RafiqApp.test.tsx` and are there on `main`; state probably leaks between the tests
  of that file (not investigated).
- `tests/test_referral_api.py` runs the whole visit (consent to referral) with the real modules. Only Whisper is
  replaced, by a synthetic result.
- A headless Chrome run against the real backend and the real price list, Whisper replaced the same way, passed:
  invented code refused, Form 17 "no" shows "ready", "yes" shows the three tariffs and then the secretary, and
  without the CSV the curated services work. Its scripts are not in the repository.
- A second run with a plan of two requests (knee X-ray and knee MRI) showed two separate suggestion lists, and
  pressing one went on to Form 17 and a stored referral.

## Not tested

- Real speech: no Whisper model and no recordings on this machine. So `tests/e2e_react/e2e.mjs` was not run (its
  changed line is only syntax-checked), and most of `tests/test_api.py` is skipped.
- `ui/referral_screen.py` in a running Streamlit app (its unit tests pass).
- Hebrew wording and the machine-translated names: not reviewed by a speaker or a clinician.
- Semantic search thresholds: calibrated on this price list, not clinically validated.

Known display point: the patient card lists its values without labels, so "عند السكرتيرة" repeats.
