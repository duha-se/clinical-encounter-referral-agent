"""POST /api/visits/{id}/referral with the real referral module, through the whole visit: consent, upload,
transcription, review, approval, documentation agent, note approval, referral. Only Whisper is replaced, by a
synthetic result (nothing here comes from a real visit), so these run without the local recordings."""
from __future__ import annotations

import io
import math
import os
import struct
import time
import wave
from unittest import mock

from api import visits as v
from core.validate_schemas import validate
from services_guide import moh_catalog
from tests.test_api import ApiCase
from tests.test_pipeline import fake_engine_factory
from tests.test_rag_codes import write_csv

SENTENCES = ["مرحبا، شو بتشكي؟", "بدي أعمل الفحص اللي حكينا عنه.", "رح أطلب صورة أشعة للركبة."]
ROLES = ["doctor", "patient", "doctor"]


def synthetic_wav(seconds: int = 4, rate: int = 16000) -> bytes:
    """Harmonics in syllable-like bursts, so the audio checks find "speech". The fake engine does not listen to it."""
    def sample(i: int) -> int:
        t = i / rate
        burst = max(0.0, math.sin(2 * math.pi * 3 * t)) ** 2
        pitch = 130 + 40 * math.sin(2 * math.pi * 0.7 * t)
        return int(9000 * burst * sum(math.sin(2 * math.pi * pitch * k * t) / k for k in range(1, 8)) / 2)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", sample(i)) for i in range(seconds * rate)))
    return out.getvalue()


def raw_transcript() -> dict:
    segments = []
    for i, text in enumerate(SENTENCES):
        start, words = 0.2 + i, text.split()
        step = 0.8 / len(words)
        segments.append({"id": i, "seek": 0, "start": start, "end": start + 0.8, "text": " " + text, "tokens": [],
                         "temperature": 0.0, "avg_logprob": -0.1, "compression_ratio": 1.2, "no_speech_prob": 0.01,
                         "words": [{"word": " " + w, "start": start + n * step, "end": start + (n + 1) * step,
                                    "probability": 0.99} for n, w in enumerate(words)]})
    return {"text": " ".join(SENTENCES), "language": "ar", "segments": segments}


class ReferralApiTests(ApiCase):
    def setUp(self):
        with mock.patch("tests.test_api.fake_engine_factory", lambda: fake_engine_factory(raw_transcript())):
            super().setUp()
        self.use_csv(write_csv(self.tmp / "list.csv"))
        self.c, self.h = self.client()

    def use_csv(self, path):
        patch = mock.patch.dict(os.environ, {moh_catalog.CSV_ENV: str(path), "RAFIQ_RAG_SEMANTIC": "0"})
        patch.start()
        self.addCleanup(patch.stop)

    def post(self, path, **kwargs):
        r = self.c.post(f"/api/visits/{self.vid}{path}", headers=self.h, **kwargs)
        self.assertEqual(r.status_code, 200, f"{path}: {r.text}")
        return r.json()

    def view(self):
        return self.c.get(f"/api/visits/{self.vid}", headers=self.h).json()["visit"]

    def approved_note(self):
        self.vid = self.visit(self.c, self.h)
        self.post("/consent", json={"source": "upload"})
        r = self.c.put(f"/api/visits/{self.vid}/audio", content=synthetic_wav(), headers=self.h)
        self.assertEqual(r.status_code, 200, r.text)
        self.post("/start", json={})
        end = time.monotonic() + 60
        while (view := self.view())["phase"] == "processing" and time.monotonic() < end:
            time.sleep(0.1)
        self.assertEqual(view["phase"], "review", view)
        for seg, role in zip(view["transcript"]["segments"], ROLES):
            self.post("/review/segment_speaker", json={"segment_id": seg["id"], "role": role})
            for w in seg["warnings"]:
                if w["blocking"] and w["status"] == "open":
                    self.post("/review/keep", json={"segment_id": seg["id"], "warning_id": w["id"]})
            self.post("/review/save", json={"segment_id": seg["id"], "text": seg["text"], "verified": True})
        self.assertTrue(self.post("/approve-transcript", json={"attested": True})["visit"].get("encounter"))
        drafted = self.post("/draft")
        self.assertTrue(drafted["ok"], drafted["reasons"])
        for section in drafted["visit"]["encounter"]["note"]["sections"]:
            for statement in section["statements"]:
                if statement.get("source_type") == "system_suggestion":
                    self.post(f"/statements/{statement['statement_id']}/decision", json={"decision": "rejected"})
        approved = self.post("/note/decision", json={"decision": "approved"})
        self.assertTrue(approved["ok"], approved["reasons"])
        self.assertTrue(approved["visit"]["referral_module"])

    def events(self):
        return {e["event"]: e for e in self.c.get("/api/audit", params={"visit_id": self.vid}).json()["events"]}

    def refused(self, reasons_of):
        self.assertFalse(reasons_of["ok"])
        self.assertTrue(reasons_of["reasons"])
        self.assertEqual(reasons_of["visit"]["phase"], "note_approved")
        self.assertIsNone(reasons_of["visit"]["encounter"]["referral"])

    def test_the_referral_module_is_there(self):
        self.assertTrue(v.referral_available())

    def test_nothing_is_created_without_a_listed_code_and_an_answer(self):
        self.approved_note()
        url = f"/api/visits/{self.vid}/referral"
        r = self.c.post(url, json={"service_code": "99999", "needs_form17": True}, headers=self.h)
        self.assertEqual((r.status_code, r.json()["error"]), (422, "unknown_service_code"))
        for answer in ("yes", 1):
            r = self.c.post(url, json={"service_code": "71550", "needs_form17": answer}, headers=self.h)
            self.assertEqual((r.status_code, r.json()["error"]), (422, "invalid_input"))
        self.refused(self.post("/referral", json={"service_code": "71550"}))  # no default for Form 17
        self.refused(self.post("/referral"))  # the old request, without a body
        self.assertNotIn("service_selected", self.events())

    def test_without_form17_the_referral_is_ready(self):
        self.approved_note()
        answer = self.post("/referral", json={"service_code": "71550", "needs_form17": False})
        self.assertTrue(answer["ok"], answer["reasons"])
        self.assertEqual(answer["visit"]["phase"], "referral_ready")
        referral = answer["visit"]["encounter"]["referral"]
        self.assertEqual(validate("referral", referral), [])
        self.assertEqual((referral["schema_version"], referral["next_step"], referral["doctor_approved"]),
                         ("1.2", "referral_ready", True))
        self.assertEqual(referral["service"]["codes"][0]["code"], "71550")
        self.assertEqual(referral["service"]["name_ar_source"], "machine_unreviewed")
        self.assertEqual(referral["copay"], {"amount": None, "currency": "ILS", "exempt": None})
        self.assertNotIn("tariffs", referral)
        events = self.events()
        self.assertEqual(events["service_selected"]["details"], {"service_code": "71550", "needs_form17": False})
        self.assertEqual(events["referral_created"]["actor"], events["service_selected"]["actor"])
        self.assertNotEqual(events["referral_created"]["actor"], "system")
        stored = self.services.store.one("SELECT body FROM documents WHERE visit_id = ? AND kind = 'referral'", self.vid)
        self.assertIn('"71550"', stored["body"])
        self.assertEqual(self.view()["encounter"]["referral"], referral)  # still there after a reload

    def test_with_form17_the_tariffs_and_the_secretary(self):
        self.approved_note()
        referral = self.post("/referral", json={"service_code": "71550", "needs_form17": True})["visit"]["encounter"]["referral"]
        self.assertEqual(validate("referral", referral), [])
        self.assertEqual(referral["tariffs"], {"price_A": 31, "price_B": 32, "price_C": 33})
        self.assertEqual((referral["next_step"], referral["handoff_type"]), ("secretary", 3))

    def test_without_the_price_list_the_curated_services_still_work(self):
        self.use_csv(self.tmp / "absent.csv")
        self.approved_note()
        r = self.c.post(f"/api/visits/{self.vid}/referral", json={"service_code": "71550", "needs_form17": True},
                        headers=self.h)
        self.assertEqual((r.status_code, r.json()["error"]), (422, "unknown_service_code"))
        answer = self.post("/referral", json={"service_code": "73721", "needs_form17": True})
        self.assertTrue(answer["ok"], answer["reasons"])
        referral = answer["visit"]["encounter"]["referral"]
        self.assertEqual(referral["service"]["service_id"], "svc_mri_knee")
        self.assertNotIn("tariffs", referral)
