"""Warning-level diff of two evaluate_guardrails.py outputs (for example before and after a guardrails change).

    python transcription/diff_guardrails.py before.json after.json [--show TYPE... | --show all]

Without --show it prints counts of added and removed warnings per mode and type. With --show it also prints each
changed warning with the start of its segment text: that output quotes the transcript, so do not paste it into the
repository or an issue.
"""
import collections, json, sys
a, b = (json.load(open(f, encoding="utf-8")) for f in sys.argv[1:3])
show = sys.argv[sys.argv.index("--show") + 1:] if "--show" in sys.argv else []
key = lambda w: (w["segment_text"], w["type"], w["text"], str(w["polarity"]), str(w["term_id"]))
tot = collections.Counter(); rows = []
for visit in a["visits"]:
    for mode in ("reference", "asr"):
        A = collections.Counter(key(w) for w in a["visits"][visit][mode]["warnings"])
        B = collections.Counter(key(w) for w in b["visits"][visit][mode]["warnings"])
        for k, n in (A - B).items(): tot[(mode, "removed", k[1])] += n; rows.append(("-", visit, mode, k))
        for k, n in (B - A).items(): tot[(mode, "added", k[1])] += n; rows.append(("+", visit, mode, k))
print(sys.argv[2].split("/")[-1], dict(sorted(tot.items())))
for sign, visit, mode, k in rows:
    if k[1] in show or "all" in show:
        print(f"  {sign} {visit[-11:]} {mode[:3]} {k[1]} '{k[2]}' pol={k[3]} id={k[4]} | {k[0][:110]}")
