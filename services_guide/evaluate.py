"""Score the plan suggestions on tests/rag_eval_cases.json.

    python -m services_guide.evaluate              # summary
    python -m services_guide.evaluate --failures   # and every dev case that is not right

The cases were written by the developer, not reviewed by a clinician. ``dev`` was
used for tuning. ``holdout`` was not looked at case by case, but the same author
wrote it and the word lists, so it flatters them. ``fresh`` was written after the
settings were frozen and is the honest estimate; do not tune on it.
Needs the local price list; without the embedding model the numbers are those of
word search only.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

CASES = Path(__file__).resolve().parent.parent / "tests" / "rag_eval_cases.json"
TOP = 5


def load_cases() -> list[dict[str, Any]]:
    return json.loads(CASES.read_text(encoding="utf-8"))["cases"]


def note_for(plan: str) -> dict[str, Any]:
    """A synthetic approved note whose plan is one doctor statement."""
    from core.validate_schemas import validate

    note = {"schema_version": "1.1", "encounter_id": "enc_eval", "language": "he", "status": "approved",
            "approval": {"decided_by": "dr_eval", "decided_at": "2026-12-29T10:00:00Z"},
            "sections": [{"name": "plan", "statements": [
                {"id": 1, "text": plan, "kind": "doctor_statement", "source_ids": [1]}]}]}
    issues = validate("note", note)
    if issues:
        raise ValueError(f"the evaluation note does not follow note.schema.json: {issues[0]}")
    return note


def shown_codes(plan: str) -> list[str]:
    """The codes the doctor would be offered for this plan, in order."""
    from services_guide.referral_agent import suggest_referrals

    codes: list[str] = []
    for item in suggest_referrals(note_for(plan))["items"]:
        for suggestion in item["suggestions"]:
            codes += [c["code"] for c in suggestion["suggested_codes"] if c["authority"] == "MOH"]
    return list(dict.fromkeys(codes))


def score(cases: list[dict[str, Any]], results: dict[str, list[str]]) -> dict[str, Any]:
    positive = top1 = hits = wanted = shown = wrong = negative = noisy = 0
    for case in cases:
        codes = results[case["id"]][:TOP]
        fine = set(case["expected"]) | set(case["also_ok"])
        shown += len(codes)
        wrong += sum(c not in fine for c in codes)
        if case["expected"]:
            positive += 1
            top1 += bool(codes) and codes[0] in fine
            wanted += len(case["expected"])
            hits += sum(c in codes for c in case["expected"])
        else:
            negative += 1
            noisy += any(c not in fine for c in codes)
    return {"cases": len(cases), "top1": top1 / positive, "recall5": hits / wanted, "wrong": wrong,
            "shown": shown, "wrong_share": wrong / shown if shown else 0.0, "noisy_empty": noisy,
            "empty_cases": negative}


def evaluate() -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
    cases = [c for c in load_cases() if not c.get("needs_human_check")]
    results = {c["id"]: shown_codes(c["plan"]) for c in cases}
    splits = {"dev": [c for c in cases if c["split"] == "dev"],
              "holdout": [c for c in cases if c["split"] == "holdout"],
              "fresh": [c for c in cases if c["split"] == "fresh"], "all": cases}
    return {name: score(part, results) for name, part in splits.items()}, results


def summary(metrics: dict[str, dict[str, Any]]) -> str:
    return "\n".join(
        f"{name:8} n={m['cases']:2}  top1={m['top1']:.0%}  recall5={m['recall5']:.0%}  "
        f"wrong={m['wrong']}/{m['shown']} ({m['wrong_share']:.0%})  "
        f"empty-expected showing something={m['noisy_empty']}/{m['empty_cases']}"
        for name, m in metrics.items())


def main() -> int:
    from services_guide import moh_index

    index = moh_index.default_index()
    if index is None:
        print("price list not found (services_guide/data/)", file=sys.stderr)
        return 1
    index.warm(wait=True)
    metrics, results = evaluate()
    print(f"semantic: {index.state}")
    print(summary(metrics))
    if "--failures" in sys.argv:
        for case in load_cases():
            if case.get("needs_human_check") or case["split"] != "dev":
                continue
            codes = results[case["id"]][:TOP]
            fine = set(case["expected"]) | set(case["also_ok"])
            missed = [c for c in case["expected"] if c not in codes]
            extra = [c for c in codes if c not in fine]
            if missed or extra:
                print(f"  {case['id']} {case['plan']!r}: missed={missed} wrong={extra}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
