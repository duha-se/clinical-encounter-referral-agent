# Note for Duha: the referral path is wired (branch `Jana`)

From Jana (P3). Nothing here is pushed or merged. Transcript → note → referral now works end to end
with your orchestrator, P2's drafter and the Services Guide. Every number below was run, not assumed.

## What changed in files you own

| File | Change | Why |
|---|---|---|
| `schemas/referral.schema.json` | v1.2: `copay.exempt` may be `null`; `locations[].languages` may be empty; optional `next_step` (`secretary` / `referral_ready`); optional `verification_status` on each code | Form 17, copay, coverage and location are unknown. The module says so instead of inventing them. |
| `tests/fixtures.py`, `core/demo_modules.py` | `schema_version` "1.1" → "1.2". Nothing else. | The demo stub already fits v1.2. |
| `core/orchestrator.py` | New `ModuleRefusal` (a module declines on purpose with a static reason code). `_call` reports it as that reason and audits `module_refused`; no retry, not `module_failed`. `refer(enc, decided_by=None, *, service_id=None, needs_form17=None)`. The two answers are passed to the module only when given. `decided_by` is checked like your other steps and recorded as the actor of `referral_created`. | The doctor must choose a service and answer the Form 17 question; "not found" and "several found" are honest answers, not crashes. |
| `i18n/ar.json`, `en.json`, `he.json` | `reason.service_not_found`, `service_needs_review`, `service_multiple`, `service_no_explicit_services`, `form17_answer_required`, `unknown_service`, and a `referral` namespace (identical keys in all three) | Messages for the refusals and the new screen. |
| `core/demo_flow.py` | The last step `issue_referral` is now expected to be **blocked** (`DemoStep("issue_referral", False)`) and calls `refer(enc, doctor_id)` with no service and no Form 17 answer. Docstring updated. `i18n/*.json`: the text of `demo.step_issue_referral` says so. | With the real `build_referral` wired, the old step could never succeed: the real drafter does not guess a service, and the script must not choose one for the doctor. The demo page was stuck on its last step. Now it ends with the "blocked, as expected" message, and the referral is made by hand on the Referral page. If you prefer a scripted demo that completes, pass `service_id` and `needs_form17` in this step; I chose not to, because it would show a referral the doctor did not choose. |
| `tests/test_demo_flow.py`, `scripts/evaluate_e2e.py` | These two use the real `build_referral` for the demo run (the timing run in the script too). The tests expect the last step blocked with `form17_answer_required`, state `NOTE_APPROVED`, no referral, and a `module_refused` audit event. | They depended on the demo stub referral, which always succeeds. |

## What is new

* `services_guide/referral.py`: `build_referral(note, transcript, *, service_id=None, needs_form17=None)`.
  `core/wiring.py` already loads it. Its refusals are `ModuleRefusal`s.
* `ui/referral_screen.py`: `render(ctx)`. Suggestions with codes and an "unverified" badge, manual search,
  a required Yes/No Form 17 question with no default, then "go to the secretary" or "the referral is ready".
  Every action goes through `ctx.orchestrator` on a copy of the encounter. Note text is shown with `st.text` only.
* Two catalog services: knee MRI (MoH 73721) and knee X-ray (MoH 73560).

## What I did NOT touch

`app.py`, `ui/layout.py`, `core/wiring.py`, `core/validate_schemas.py`, `tests/harness.py`,
`transcription/`, `documentation_agent/`, the note and transcript schemas.

## Behaviour you should know

* Unknown is never invented: location, copay amount, copay exemption, coverage and appointment
  confirmation are `null` or "عند السكرتيرة". Form 17 yes → `handoff_type` 3, `next_step` "secretary".
  Form 17 no → `handoff_type` 1, `next_step` "referral_ready".
* `build_referral` returns `doctor_approved: False`; `refer()` sets the real value, as before.
* A note with no explicit service, an unknown service, several services (no pick) or a service under
  review is refused with a reason; a service under review cannot be forced by id.
* The reason codes are static; audit details hold ids and codes, never note text.

## Limits, stated plainly

* All codes are MoH codes and `unverified`. 73721 is the general lower-extremity-joints MRI; the price
  list has no knee-specific MRI code, so it is shown under its official name.
* The v1.2 code object has no `issuer`, so a hospital issuer would be lost if one were ever added.
* D1–D5 (pending selection storage and a separate confirmation step, `referral_selected` /
  `referral_confirmed`) are **not** implemented: `refer()` still creates the referral in one step.
  The guardrails check consistency, not authenticity; there is no HMAC or signing.
* `streamlit` is not installed on my machine, so the 22 streamlit tests are skipped here, and the screen
  was tested through a recording stand-in for `st`, not in a browser. Please run `streamlit run app.py`
  and the skipped tests once on a machine that has it.
* `tests/test_e2e.py::MultilingualAndHostileInputTests::test_hostile_text_is_inert_everywhere` fails with
  `WinError 32` (an unclosed SQLite connection near line 144). It failed before my changes too.

## Check

`python -m pytest -q` → everything passes except that one test. `python -m services_guide.run_scenarios` → all pass.
