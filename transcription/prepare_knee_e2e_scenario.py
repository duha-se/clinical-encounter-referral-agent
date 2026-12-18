"""A short SYNTHETIC Arabic visit inside the Documentation Agent's supported scope, for the real end-to-end test.

The P2 agent (documentation_agent/) drafts only: a patient's whole-segment knee-pain report, a patient's whole-segment
allergy denial and a doctor's whole-segment knee imaging order, and it needs `speaker` on every segment. This visit
contains exactly those statements, each as its own turn, inside an ordinary conversation, so that the whole chain can
be tested for real: macOS TTS (two pitch profiles of the one Arabic voice) -> Whisper Turbo -> automatic speaker
identification -> clinician review -> Orchestrator.start -> P2 draft_note.

Not a real patient. Not a recording of a person. Refuses to overwrite.

    python transcription/prepare_knee_e2e_scenario.py
    python transcription/synthesize_arabic_tts.py --scenario e2e_knee_01
"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "data" / "sample_audio" / "arabic_synthetic"
NAME = "e2e_knee_01"
SCRIPT = [
    ("doctor", "مرحبا، تفضلي اقعدي. شو مالك اليوم؟"),
    ("patient", "عندي وجع بالركبة اليمين من أسبوعين."),
    ("doctor", "صار معك ضربة أو وقعة قبل هيك؟"),
    ("patient", "لا، ما وقعت. بس بتتعب لما أطلع الدرج."),
    ("doctor", "عندك حساسية من أي دوا؟"),
    ("patient", "ما عندي حساسية."),
    ("doctor", "تمام. خليني أشوف الحركة، ارفعي إجرك شوي."),
    ("patient", "هيك؟ في شوية شد بس."),
    ("doctor", "بطلب صورة أشعة للركبة."),
    ("patient", "ماشي، شكراً دكتور."),
    ("doctor", "الله يعافيكي، ارجعيلي بعد الصورة."),
]
EXPECTED_NOTE = {  # what P2 is expected to draft from the approved, speaker-labelled transcript
    "knee_pain": {"turn": 1, "side": "right", "duration": "two_weeks"},
    "allergy_denial": {"turn": 5},
    "order": {"turn": 8, "exam": "knee x-ray"},
}


def main() -> int:
    folder = ROOT / NAME
    if folder.exists():
        print(f"refusing to overwrite {folder}", file=sys.stderr)
        return 1
    folder.mkdir(parents=True)
    script = [{"turn": i, "speaker": spk, "text": text} for i, (spk, text) in enumerate(SCRIPT)]
    (folder / "script.json").write_text(json.dumps(script, ensure_ascii=False, indent=1), encoding="utf-8")
    (folder / "ground_truth.txt").write_text("\n".join(t for _, t in SCRIPT), encoding="utf-8")
    meta = {"scenario": NAME, "language": "ar", "data_classification": "synthetic",
            "purpose": "end-to-end test: transcription + speaker identification + review + P2 documentation agent",
            "voice_roles": {"doctor": "m1", "patient": "f1"}, "expected_note": EXPECTED_NOTE,
            "created": date.today().isoformat(), "created_by": "transcription/prepare_knee_e2e_scenario.py"}
    (folder / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(folder)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
