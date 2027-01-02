"""Summarize an evaluate_guardrails.py output: expected findings (reference mode) and warning counts (both modes).

    python transcription/score_guardrails.py <eval.json> [--fails]

Prints counts only, except with --fails, which prints each failed expectation with its reason (no transcript text).
Used by transcription/run_guardrails_eval.sh.
"""
import collections, json, sys

d = json.load(open(sys.argv[1], encoding="utf-8"))
tot = ok = 0
types = {"reference": collections.Counter(), "asr": collections.Counter()}
fails = []
for name, v in d["visits"].items():
    ex = v["reference"]["expectations"]
    tot += len(ex); ok += sum(e["ok"] for e in ex)
    fails += [(name, e) for e in ex if not e["ok"]]
    for mode in ("reference", "asr"):
        if mode in v:
            types[mode].update(v[mode]["summary"]["by_type"])
print(f"{sys.argv[1]}: expectations {ok}/{tot}")
for mode, c in types.items():
    print(f"  {mode}: " + ", ".join(f"{k}={c[k]}" for k in sorted(c)))
if "--fails" in sys.argv:
    for name, e in fails:
        print(f"  FAIL {name} t{e['turn']} {e['term_id']} expected={e['expected']} got={e['reported']} | {e['why']}")
