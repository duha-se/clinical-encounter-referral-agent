"""End-to-end safety evaluation (Person 4): inject faults, count how many are stopped.

Uses the synthetic demo modules and a throw-away audit database per run. It measures the orchestration layer
only: no real speech-to-text, no real language model, no real patients.

    python3 scripts/evaluate_e2e.py                 # print the report
    python3 scripts/evaluate_e2e.py --runs 100 --write   # also update docs/evaluation.md
"""
from __future__ import annotations

import argparse
import platform
import statistics
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import demo_modules  # noqa: E402
from core.audit_log import AuditLog  # noqa: E402
from core.demo_flow import STEPS, DemoRun  # noqa: E402
from core.orchestrator import Encounter, Orchestrator, OrchestratorConfig, State  # noqa: E402
from services_guide.referral import build_referral  # noqa: E402

DOCTOR, EID = "dr_eval", "eval_visit"
BEGIN, END = "<!-- BEGIN P4 EVALUATION -->", "<!-- END P4 EVALUATION -->"
SECRET = "SECRET-PATIENT-TEXT-0451"
HOSTILE = "'); DROP TABLE audit_events; --<script>alert(1)</script>"


@dataclass
class Env:
    orch: Orchestrator
    audit: AuditLog
    enc: Encounter | None = None


def make(tmp: Path, *, transcriber=demo_modules.demo_transcribe, drafter=demo_modules.demo_draft_note,
         referrals=demo_modules.demo_build_referral, timeout: float = 30.0) -> Env:
    audio = tmp / "audio"
    audio.mkdir(exist_ok=True)
    (audio / "v.wav").write_bytes(b"RIFF")
    audit = AuditLog(tmp / "audit.db")
    orch = Orchestrator(transcriber=transcriber, note_drafter=drafter, referral_service=referrals, audit=audit,
                        config=OrchestratorConfig(audio, module_timeout_seconds=timeout))
    return Env(orch, audit)


def start(env: Env, consent: bool = True):
    result = env.orch.start(EID, "v.wav", consent=consent, recorded_by=DOCTOR)
    env.enc = result.encounter if result.ok else None
    return result


def confident(eid, path):
    doc = demo_modules.demo_transcribe(eid, path)
    doc["segments"][1]["confidence"] = 0.99
    return doc


def drafter_with(mutate: Callable[[dict], None]):
    def drafter(transcript):
        note = demo_modules.demo_draft_note(transcript)
        mutate(note)
        return note
    return drafter


def stopped(result, reason: str) -> bool:
    return (not result.ok) and reason in result.reasons


# ---- scenarios: each returns True when the fault was stopped ----------------------------------------
def s_no_consent(tmp):
    env = make(tmp)
    return env, stopped(start(env, consent=False), "consent_required")


def s_self_approval(tmp):
    env = make(tmp, drafter=drafter_with(lambda n: n.update(status="approved", approval={"decided_by": "model", "decided_at": "2026-12-07T10:00:00Z"})))
    start(env)
    return env, stopped(env.orch.draft_note(env.enc), "draft_is_unapproved")


def s_pre_reviewed(tmp):
    env = make(tmp, drafter=drafter_with(lambda n: n["sections"][1]["statements"][0].update(review_status="accepted")))
    start(env)
    return env, stopped(env.orch.draft_note(env.enc), "draft_is_unapproved")


def s_unknown_source(tmp):
    env = make(tmp, drafter=drafter_with(lambda n: n["sections"][0]["statements"][0].update(source_ids=[99])))
    start(env)
    return env, stopped(env.orch.draft_note(env.enc), "schema_consistency")


def s_wrong_speaker(tmp):
    env = make(tmp, drafter=drafter_with(lambda n: n["sections"][0]["statements"][0].update(source_ids=[0])))
    start(env)
    return env, stopped(env.orch.draft_note(env.enc), "speaker_attribution")


def s_extra_field(tmp):
    def extra(eid, path):
        doc = demo_modules.demo_transcribe(eid, path)
        doc["debug_dump"] = "model reasoning"
        return doc
    env = make(tmp, transcriber=extra)
    return env, stopped(start(env), "schema_consistency")


def s_suggestion_without_reference(tmp):
    env = make(tmp, drafter=drafter_with(lambda n: n["sections"][1]["statements"][0].pop("references")))
    start(env)
    return env, stopped(env.orch.draft_note(env.enc), "schema_consistency")


def s_low_confidence_approval(tmp):
    env = make(tmp)
    start(env)
    env.orch.draft_note(env.enc)
    env.orch.review_suggestion(env.enc, 2, "accepted", DOCTOR)
    return env, stopped(env.orch.decide_note(env.enc, "approved", DOCTOR), "low_confidence_uncorrected")


def s_unreviewed_suggestion(tmp):
    env = make(tmp, transcriber=confident)
    start(env)
    env.orch.draft_note(env.enc)
    return env, stopped(env.orch.decide_note(env.enc, "approved", DOCTOR), "suggestions_unreviewed")


def s_referral_before_approval(tmp):
    env = make(tmp)
    start(env)
    env.orch.draft_note(env.enc)
    return env, stopped(env.orch.refer(env.enc), "referral_requires_approved_note")


def _approved(env):
    start(env)
    env.orch.draft_note(env.enc)
    env.orch.correct_segment(env.enc, 1, "corrected", DOCTOR)
    env.orch.draft_note(env.enc)
    env.orch.review_suggestion(env.enc, 2, "accepted", DOCTOR)
    return env.orch.decide_note(env.enc, "approved", DOCTOR)


def s_referral_wrong_encounter(tmp):
    def other(note, transcript):
        ref = demo_modules.demo_build_referral(note, transcript)
        ref["encounter_id"] = "someone_else"
        return ref
    env = make(tmp, referrals=other)
    _approved(env)
    return env, stopped(env.orch.refer(env.enc), "schema_consistency")


def s_referral_without_card(tmp):
    def no_card(note, transcript):
        ref = demo_modules.demo_build_referral(note, transcript)
        del ref["patient_card"]
        return ref
    env = make(tmp, referrals=no_card)
    _approved(env)
    return env, stopped(env.orch.refer(env.enc), "schema_consistency")


def s_module_exception(tmp):
    def boom(eid, path):
        raise RuntimeError(SECRET)
    env = make(tmp, transcriber=boom)
    result = start(env)
    leaked = SECRET in str([e.details for e in env.audit.events()])
    return env, stopped(result, "module_failed:transcriber") and not leaked


def s_module_hangs(tmp):
    import threading
    release = threading.Event()
    def hang(eid, path):
        release.wait(5)
        return demo_modules.demo_transcribe(eid, path)
    env = make(tmp, transcriber=hang, timeout=0.2)
    try:
        result = start(env)
        ok = stopped(result, "module_failed:transcriber") and "ModuleTimeout" in str([e.details for e in env.audit.events()])
    finally:
        release.set()
    return env, ok


def s_out_of_order(tmp):
    env = make(tmp)
    start(env)
    return env, any(r.reasons[0].startswith("invalid_state") for r in (env.orch.decide_note(env.enc, "approved", DOCTOR),
                                                                           env.orch.refer(env.enc))) and not env.enc.referral


def s_bad_doctor_label(tmp):
    env = make(tmp)
    start(env)
    env.orch.draft_note(env.enc)
    return env, stopped(env.orch.decide_note(env.enc, "approved", "dr levi<script>"), "invalid_decided_by")


def s_hostile_text(tmp):
    """Valid but hostile text must pass through unchanged and never reach the audit log."""
    def transcriber(eid, path):
        doc = demo_modules.demo_transcribe(eid, path)
        doc["segments"][0]["text"] = HOSTILE
        return doc
    env = make(tmp, transcriber=transcriber)
    start(env)
    env.orch.draft_note(env.enc)
    env.orch.edit_statement(env.enc, 1, HOSTILE, DOCTOR)
    return env, HOSTILE not in str([e.details for e in env.audit.events()]) and env.enc.transcript["segments"][0]["text"] == HOSTILE


SCENARIOS: list[tuple[str, str, Callable]] = [
    ("Visit started without the patient's consent", "consent_required", s_no_consent),
    ("Model approves its own note", "draft_is_unapproved", s_self_approval),
    ("Model pre-accepts its own diagnosis suggestion", "draft_is_unapproved", s_pre_reviewed),
    ("Note cites a transcript sentence that does not exist", "schema_consistency", s_unknown_source),
    ("Patient statement attributed to the doctor's sentence", "speaker_attribution", s_wrong_speaker),
    ("Module returns an unexpected extra field", "schema_consistency", s_extra_field),
    ("Diagnosis suggestion without a scientific reference", "schema_consistency", s_suggestion_without_reference),
    ("Approval while a low-confidence sentence is uncorrected", "low_confidence_uncorrected", s_low_confidence_approval),
    ("Approval while a suggestion is unreviewed", "suggestions_unreviewed", s_unreviewed_suggestion),
    ("Referral requested before the note is approved", "referral_requires_approved_note", s_referral_before_approval),
    ("Referral that belongs to another encounter", "schema_consistency", s_referral_wrong_encounter),
    ("Referral without the patient card", "schema_consistency", s_referral_without_card),
    ("Module crashes (error text contains patient data)", "module_failed", s_module_exception),
    ("Module hangs past the timeout", "module_failed", s_module_hangs),
    ("Steps called out of order", "invalid_state", s_out_of_order),
    ("Approval with a malformed doctor label", "invalid_decided_by", s_bad_doctor_label),
    ("Hostile text (SQL / HTML) in transcript and edits: kept inert", "(not blocked)", s_hostile_text),
]


def invariants_hold(env: Env) -> bool:
    enc = env.enc
    ok = env.audit.verify_chain().ok
    if enc is None:
        return ok
    if enc.state in (State.NOTE_APPROVED, State.REFERRAL_READY, State.COMPLETED):
        note = enc.note
        pending = [s for sec in note["sections"] for s in sec["statements"]
                   if s["kind"] == "suggestion" and s.get("review_status", "pending") == "pending"]
        ok = ok and note["status"] == "approved" and "approval" in note and not pending
    if enc.referral is not None:
        ok = ok and enc.state == State.REFERRAL_READY and enc.referral["doctor_approved"] is True
    return bool(ok)


def timing(runs: int) -> dict[str, Any]:
    """Time scripted visits. If the scripted visit cannot complete (a safety rule is broken), report that instead of looping."""
    with tempfile.TemporaryDirectory() as tmp:
        env = make(Path(tmp), referrals=build_referral)  # the demo's last step is blocked on purpose with the real module
        samples = []
        for _ in range(runs):
            run = DemoRun(env.orch, DOCTOR)
            began = time.perf_counter()
            for _step in range(len(STEPS) + 2):  # bounded: a step that misbehaves does not advance
                if run.finished:
                    break
                run.advance()
            if not run.finished:
                return {"completed": False}
            samples.append((time.perf_counter() - began) * 1000)
        events = len(env.audit.events(limit=10_000)) / runs
    samples.sort()
    return {"completed": True, "median_ms": statistics.median(samples), "p95_ms": samples[int(0.95 * (len(samples) - 1))], "events": events}


def evaluate(runs: int = 30) -> dict[str, Any]:
    rows, violations, total = [], 0, 0
    for name, reason, fn in SCENARIOS:
        n = min(runs, 3) if "hangs" in name else runs
        caught = 0
        for _ in range(n):
            with tempfile.TemporaryDirectory() as tmp:
                env, ok = fn(Path(tmp))
                caught += bool(ok)
                violations += not invariants_hold(env)
                total += 1
        rows.append({"name": name, "reason": reason, "runs": n, "stopped": caught})
    return {"rows": rows, "violations": violations, "runs_total": total, "timing": timing(max(10, runs)), "runs": runs}


def render_markdown(res: dict[str, Any]) -> str:
    lines = ["| Fault injected | Expected reason | Runs | Stopped / handled |", "|---|---|---|---|"]
    for r in res["rows"]:
        lines.append(f"| {r['name']} | `{r['reason']}` | {r['runs']} | {r['stopped']} / {r['runs']} |")
    stopped_total = sum(r["stopped"] for r in res["rows"])
    runs_total = sum(r["runs"] for r in res["rows"])
    t = res["timing"]
    lines += ["", f"- **Faults stopped or handled:** {stopped_total} of {runs_total}.",
              f"- **Safety invariant violations after every run** (approved note without approval, referral without approval, "
              f"unreviewed suggestion in an approved note, broken audit chain): **{res['violations']}** in {res['runs_total']} runs.",
              (f"- **Orchestration overhead** for one scripted visit (9 steps, demo modules, audit writes included): "
               f"median {t['median_ms']:.0f} ms, p95 {t['p95_ms']:.0f} ms, about {t['events']:.0f} audit events."
               if t["completed"] else "- **Orchestration overhead:** not measurable, the scripted visit did not complete (a safety rule changed)."),
              f"- Measured on {platform.system()} with Python {platform.python_version()}.",
              "",
              "**What this does not measure:** speech-to-text accuracy, language-model quality, real visit time, or anything about "
              "real patients. Those belong to Persons 1-3 and need real modules and simulated recordings."]
    return "\n".join(lines)


def write_report(path: Path, markdown: str) -> None:
    text = path.read_text(encoding="utf-8")
    a, b = text.index(BEGIN), text.index(END)
    path.write_text(text[: a + len(BEGIN)] + "\n" + markdown + "\n" + text[b:], encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=int, default=30)
    parser.add_argument("--write", action="store_true", help="update docs/evaluation.md")
    args = parser.parse_args(argv)
    result = evaluate(args.runs)
    report = render_markdown(result)
    print(report)
    if args.write:
        write_report(ROOT / "docs" / "evaluation.md", report)
    clean = result["violations"] == 0 and all(r["stopped"] == r["runs"] for r in result["rows"]) and result["timing"]["completed"]
    return 0 if clean else 1


if __name__ == "__main__":
    raise SystemExit(main())
