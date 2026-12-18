"""Real end-to-end run: recording -> Whisper Turbo -> speaker identification -> clinician review -> Orchestrator ->
the team's real Documentation Agent (documentation_agent.draft_note) -> note decision.

Nothing is mocked except the referral service (Person 3's module is not on team main). The clinician is simulated
by explicit decisions recorded in the review log and the audit log:
  * every detected voice: the proposed role is confirmed (or corrected when it is wrong against the script);
  * every flagged unit (mixed, uncertain, overlap, extra voice): the role is chosen from the script, as a clinician
    who listens would; the number of such decisions is reported;
  * every unit is ticked as reviewed; text is NOT changed (Whisper's words go to the agent as recognized).

    .venv-diarization/bin/python transcription/e2e_documentation_handoff.py --scenario arabic_synthetic/e2e_knee_01
"""
from __future__ import annotations

import argparse
import importlib
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(HERE), str(ROOT)]

import jobs  # noqa: E402
import review_flow as rf  # noqa: E402
from core.audit_log import AuditLog  # noqa: E402
from core.orchestrator import Orchestrator, OrchestratorConfig  # noqa: E402
from documentation_agent.draft_note import draft_note  # noqa: E402
from tests.fixtures import mock_referral_service  # noqa: E402

ACTOR = "dr_e2e"


def truth_role_at(utts: list[dict], start: float, end: float) -> str:
    cover: dict[str, float] = {}
    for u in utts:
        o = min(end, u["end"]) - max(start, u["start"])
        if o > 0:
            cover[u["speaker"]] = cover.get(u["speaker"], 0) + o
    return max(cover, key=cover.get) if cover else "unknown"


def norm(text: str) -> str:
    import re
    return re.sub(r"[^\w]+", " ", text).strip()


def said_in(utts: list[dict], seg: dict) -> str | None:
    """The script text of the turn that holds at least 80% of this unit's words (by each word's mid-time); None when
    no single turn does: a clinician would not rewrite such a unit into one turn's words."""
    words = [w for w in seg.get("words") or [] if w["end"] > w["start"]]
    if not words:
        return None
    votes: dict[int, int] = {}
    for w in words:
        mid = (w["start"] + w["end"]) / 2
        near = min(range(len(utts)), key=lambda i: 0 if utts[i]["start"] <= mid <= utts[i]["end"]
                   else min(abs(mid - utts[i]["start"]), abs(mid - utts[i]["end"])))
        votes[near] = votes.get(near, 0) + 1
    turn, count = max(votes.items(), key=lambda kv: kv[1])
    return utts[turn]["text"] if count >= 0.8 * len(words) else None


def wait(flow: rf.ReviewFlow, ws: rf.ReviewWorkspace, timeout: float = 900) -> None:
    end = time.monotonic() + timeout
    while ws.phase == "processing" and time.monotonic() < end:
        flow.refresh(ws)
        time.sleep(0.2)


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--scenario", required=True)
    p.add_argument("--language", default="ar")
    p.add_argument("--out", type=Path, default=HERE / "results" / "diarization")
    p.add_argument("--clinician-corrects-text", action="store_true",
                   help="the simulated clinician corrects recognition errors to what was said (the script)")
    a = p.parse_args(argv)
    folder = ROOT / "data" / "sample_audio" / a.scenario
    utts = json.loads((folder / "reference_utterances.json").read_text(encoding="utf-8"))
    report: dict = {"scenario": a.scenario, "audio_seconds": None, "steps": {}}
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "audio"
        root.mkdir()
        audit = AuditLog(Path(d) / "audit.db")
        tmod = importlib.import_module("transcription.transcribe")
        orch = Orchestrator(transcriber=tmod.transcribe, note_drafter=draft_note,
                            referral_service=mock_referral_service, audit=audit,
                            config=OrchestratorConfig(audio_root=root))
        flow = rf.ReviewFlow(audit, orch, root=root, jobs=jobs.JobRegistry())
        ws = rf.ReviewWorkspace()
        flow.update_settings(ws, language=a.language)
        assert flow.confirm_consent(ws, "upload", ACTOR, "ar") is None
        staged = flow.stage_bytes(ws, (folder / "full_visit.wav").read_bytes())
        t0 = time.perf_counter()
        fb = flow.start(ws, staged, kind="upload", actor=ACTOR, display_name="visit.wav")
        assert fb is None, fb
        wait(flow, ws)
        report["steps"]["processing_seconds"] = round(time.perf_counter() - t0, 2)
        assert ws.phase == "review", (ws.phase, ws.error)
        meta = ws.encounter.read_metadata()
        report["audio_seconds"] = meta["audio"]["processed"]["duration_s"]
        report["steps"]["asr_seconds"] = meta["asr"]["transcribe_seconds"]
        report["steps"]["speakers"] = meta["speakers"]
        s = ws.session
        sp = s.transcript["speakers"]
        report["clusters"] = [{k: c[k] for k in ("id", "seconds", "kind", "proposed_role", "evidence")} for c in sp["clusters"]]
        report["roles_status"] = sp["roles"]["status"]

        # what was proposed, against the script
        rows = []
        for seg in s.segments:
            if not seg["text"].strip():
                continue
            truth = truth_role_at(utts, seg["start"], seg["end"])
            rows.append({"id": seg["id"], "text": seg["text"], "truth": truth, "status": seg["speaker"]["status"],
                         "cluster": seg["speaker"]["cluster"], "proposed": seg["speaker"]["proposed_role"]})
        report["segments_before_review"] = rows

        # clinician: voices first (confirm the proposal, or correct it against the script)
        voice_decisions = []
        for c in sp["clusters"]:
            own = [r for r in rows if r["cluster"] == c["id"] and r["status"] == "proposed"]
            if not own:
                continue
            majority = max({r["truth"] for r in own}, key=lambda x: sum(1 for r in own if r["truth"] == x))
            role = majority if majority in ("doctor", "patient") else "unknown"
            assert flow.set_speaker_role(ws, c["id"], role, ACTOR) is None
            voice_decisions.append({"voice": c["id"], "proposed": c["proposed_role"], "decided": role,
                                    "correction": role != c["proposed_role"]})
        report["voice_decisions"] = voice_decisions
        # then every unit that must be decided one by one; and any unit whose role disagrees with the script
        unit_decisions = []
        for seg in s.segments:
            if not seg["text"].strip():
                continue
            truth = truth_role_at(utts, seg["start"], seg["end"])
            if rf.speaker_needs_decision(seg) or seg["speaker"]["role"] != truth:
                before = seg["speaker"]["status"]
                assert flow.set_segment_speaker(ws, seg["id"], truth, ACTOR) is None
                unit_decisions.append({"id": seg["id"], "status_before": before, "decided": truth})
        report["unit_decisions"] = unit_decisions
        corrections = []
        for seg in s.segments:
            text = seg["text"]
            said = said_in(utts, seg) if a.clinician_corrects_text and seg["text"].strip() else None
            if said is not None and norm(said) != norm(seg["text"]):
                corrections.append({"id": seg["id"], "recognized": seg["text"], "corrected_to": said})
                text = said
            for _ in range(3):
                for w in rf.open_required(seg):
                    assert flow.keep_as_heard(ws, seg["id"], w["id"], ACTOR) is None
                fb = flow.save_and_next(ws, seg["id"], text, True, ACTOR)
                if fb.code != "resolve_warnings":  # an edit can raise new warnings: decide them, then save again
                    break
            assert fb.code in ("saved", "all_reviewed"), fb
        report["text_corrections"] = corrections
        t1 = time.perf_counter()
        fb, result = flow.approve_and_hand_off(ws, True, ACTOR, False)
        report["steps"]["approve_and_handoff_seconds"] = round(time.perf_counter() - t1, 2)
        report["handoff"] = {"feedback": fb.code, "ok": bool(result and result.ok),
                             "reasons": list(result.reasons) if result else None}
        if not (result and result.ok):
            report["blockers"] = flow.blockers(ws, ACTOR, False)
        else:
            enc = result.encounter
            team = enc.transcript
            report["team_transcript"] = [{"id": x["id"], "speaker": x.get("speaker"), "text": x["text"]}
                                         for x in team["segments"]]
            t2 = time.perf_counter()
            r = orch.draft_note(enc)
            report["steps"]["draft_note_seconds"] = round(time.perf_counter() - t2, 3)
            report["draft_note"] = {"ok": r.ok, "reasons": list(r.reasons)}
            failed = [e.details for e in audit.events(ws.encounter_id) if e.event_type == "module_failed"]
            if failed:
                report["draft_note"]["module_failed"] = failed[-1]
            if r.ok:
                report["note"] = enc.note
                pending = [st["id"] for sec in enc.note["sections"] for st in sec["statements"] if st["kind"] == "suggestion"]
                for sid in pending:
                    orch.review_suggestion(enc, sid, "accepted", ACTOR)
                d = orch.decide_note(enc, "approved", ACTOR)
                report["note_decision"] = {"ok": d.ok, "reasons": list(d.reasons), "state": enc.state.value}
            report["audit_chain_ok"] = audit.verify_chain().ok
            report["audit_events"] = [e.event_type for e in audit.events(ws.encounter_id)]
        report["steps"]["total_seconds"] = round(time.perf_counter() - t0, 2)
    a.out.mkdir(parents=True, exist_ok=True)
    tag = "corrected" if a.clinician_corrects_text else "as_recognized"
    out = a.out / f"e2e_{a.scenario.replace('/', '_')}_{tag}_{int(time.time())}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("steps", "roles_status", "voice_decisions", "unit_decisions",
                                             "text_corrections", "handoff")
                      if k in report}, ensure_ascii=False, indent=1))
    print(json.dumps(report.get("draft_note"), ensure_ascii=False), json.dumps(report.get("note_decision"), ensure_ascii=False))
    print("written", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
