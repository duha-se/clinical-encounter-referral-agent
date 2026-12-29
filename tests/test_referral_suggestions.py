"""GET /api/visits/{id}/referral/suggestions through the real visit (only Whisper is replaced, as in
tests/test_referral_api.py). Some tests then replace the approved plan's sentences with synthetic ones."""
from __future__ import annotations

from fastapi.testclient import TestClient

from tests import test_referral_api as flow  # imported as a module, so its tests are not collected twice



class SuggestionApiTests(flow.ReferralApiTests):  # same setup and visit helpers
    def suggestions(self, c=None):
        return (c or self.c).get(f"/api/visits/{self.vid}/referral/suggestions")

    def plan(self, *sentences):
        """Synthetic plan sentences in place of the drafted ones, after approval."""
        note = self.services.visits._live[self.vid].enc.note
        section = next(s for s in note["sections"] if s["name"] == "plan")
        first = section["statements"][0]
        section["statements"] = [{**first, "id": 100 + i, "text": t} for i, t in enumerate(sentences)]

    def items(self):
        r = self.suggestions()
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["items"]

    def test_not_approved_is_409(self):
        self.vid = self.visit(self.c, self.h)
        r = self.suggestions()
        self.assertEqual((r.status_code, r.json()["error"]), (409, "note_not_approved"))

    def test_only_the_doctor_of_the_visit(self):
        self.approved_note()
        self.assertEqual(self.suggestions(TestClient(self.app)).status_code, 401)
        other, _ = self.client("basma@clinic.test", "Dr Basma")
        r = self.suggestions(other)
        self.assertEqual((r.status_code, r.json()["error"]), (404, "not_found"))

    def test_a_drafted_note_that_is_not_approved_is_409(self):
        self.approved_note()
        self.services.visits._live[self.vid].enc.note["status"] = "draft"
        self.assertEqual(self.suggestions().status_code, 409)

    def test_two_requests_give_two_lists_and_nothing_is_chosen_or_logged(self):
        self.approved_note()
        self.plan("Clinician requests an ECG", "Clinician requests a thoracic MRI")
        before = set(self.events())
        ecg, mri = self.items()
        self.assertEqual((ecg["statement_id"], ecg["text"]), (100, "Clinician requests an ECG"))
        self.assertTrue(ecg["said"])
        self.assertEqual(ecg["candidates"][0]["code"], "93000")
        self.assertIn("71550", [c["code"] for c in mri["candidates"]])
        self.assertNotIn("93000", [c["code"] for c in mri["candidates"]])
        for c in ecg["candidates"] + mri["candidates"]:
            self.assertLessEqual(len(mri["candidates"]), 5)
            self.assertLessEqual({"id", "code", "name_ar", "name_en", "name_he", "score", "name_ar_source",
                                  "matched_term"}, set(c))
            self.assertEqual(self.c.get(f"/api/services/{c['id']}").json()["code"], c["code"])  # no invented code
        self.assertEqual(set(self.events()), before)
        self.assertEqual(self.view()["phase"], "note_approved")
        answer = self.post("/referral", json={"service_code": "71550", "needs_form17": False})
        self.assertTrue(answer["ok"], answer["reasons"])

    def test_a_service_that_says_the_opposite_is_listed_without_a_code(self):
        self.approved_note()
        self.plan("Clinician requests an MRI of the knee with contrast", "No need for an ECG")
        contrast, negated = self.items()
        for item, service_id in ((contrast, "svc_mri_knee"), (negated, "svc_ecg")):
            refused = {e["id"]: e for e in item["needs_review"]}
            self.assertIn(service_id, refused)
            self.assertTrue(refused[service_id]["reason_code"])
            self.assertNotIn("code", refused[service_id])
            self.assertFalse(set(refused) & {c["id"] for c in item["candidates"]})

    def test_without_the_price_list_only_the_curated_services(self):
        self.use_csv(self.tmp / "absent.csv")
        self.approved_note()
        self.plan("Clinician requests an ECG", "Clinician requests a thoracic MRI")
        ecg, mri = self.items()
        self.assertEqual([c["id"] for c in ecg["candidates"]], ["svc_ecg"])
        self.assertTrue(all(c["id"].startswith("svc_") for c in mri["candidates"]))


for _name in [n for n in vars(flow.ReferralApiTests) if n.startswith("test_")]:
    setattr(SuggestionApiTests, _name, None)  # the referral tests run in their own file, not again here
