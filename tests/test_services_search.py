"""GET /api/services/*: the same sign-in as every clinical route, two characters at least, no invented code, and it
works without the price-list file. The accounts and the app are those of tests/test_api.py."""
from __future__ import annotations

import os
from unittest import mock

from fastapi.testclient import TestClient

from services_guide import moh_catalog
from tests.test_api import ApiCase
from tests.test_rag_codes import write_csv


class ServiceSearchTests(ApiCase):
    def setUp(self):
        # ApiCase's fake Whisper needs recordings that are not in git; nothing here transcribes
        with mock.patch("tests.test_api.fake_engine_factory", lambda: None):
            super().setUp()
        self.use_csv(write_csv(self.tmp / "list.csv"))

    def use_csv(self, path):
        patch = mock.patch.dict(os.environ, {moh_catalog.CSV_ENV: str(path), "RAFIQ_RAG_SEMANTIC": "0"})
        patch.start()
        self.addCleanup(patch.stop)

    def search(self, c, q, **params):
        return c.get("/api/services/search", params={"q": q, **params})

    def test_needs_a_signed_in_doctor_with_clinical_access(self):
        anon = TestClient(self.app)
        for url in ("/api/services/search?q=MRI", "/api/services/svc_ecg"):
            self.assertEqual(anon.get(url).status_code, 401, url)
        self.register()
        self.verify("amal@clinic.test")
        c, _ = self.login()  # verified, not approved
        r = self.search(c, "MRI")
        self.assertEqual((r.status_code, r.json()["error"]), (403, "clinician_not_approved"))

    def test_at_least_two_characters(self):
        c, _ = self.client()
        for q in ("", "M", "  M  ", "x" * 201):
            r = self.search(c, q)
            self.assertEqual((r.status_code, r.json()["error"]), (422, "invalid_input"), q)
        self.assertEqual(self.search(c, "MR").status_code, 200)

    def test_curated_first_and_tariffs_only_when_asked(self):
        c, _ = self.client()
        results = self.search(c, "MRI").json()["results"]
        curated = [r["curated"] for r in results]
        self.assertEqual(curated, sorted(curated, reverse=True))
        self.assertIn("moh_71550", [r["id"] for r in results])
        for r in results:
            self.assertLessEqual({"code", "name_ar", "name_en", "name_he", "score", "name_ar_source"}, set(r))
            self.assertNotIn("price_A", r)
        self.assertNotIn("price_A", c.get("/api/services/moh_71550").json())
        one = c.get("/api/services/moh_71550", params={"tariffs": "true"}).json()
        self.assertEqual((one["price_A"], one["price_B"], one["price_C"]), (31, 32, 33))
        self.assertEqual(one["name_ar_source"], "machine_unreviewed")
        empty = c.get("/api/services/moh_L9999", params={"tariffs": "true"}).json()
        self.assertEqual((empty["price_A"], empty["price_B"]), (None, 42))

    def test_an_invented_code_is_refused(self):
        c, _ = self.client()
        self.assertEqual(self.search(c, "99999").json()["results"], [])
        for service_id in ("moh_99999", "svc_invented", "99999", "moh_73721"):  # the last: a curated code, own id only
            r = c.get(f"/api/services/{service_id}")
            self.assertEqual((r.status_code, r.json()["error"]), (404, "not_found"), service_id)

    def test_without_the_file_or_with_a_damaged_one_the_curated_services_still_work(self):
        c, _ = self.client()
        damaged = self.tmp / "damaged.csv"
        damaged.write_text("code,name\n1,x\n", encoding="utf-8")
        for path, said in ((self.tmp / "absent.csv", "price list not found"), (damaged, "price list refused")):
            self.use_csv(path)
            with self.assertLogs("rafiq.api", "WARNING") as logs, TestClient(self.app) as started:  # startup runs
                started.cookies = c.cookies
                self.assertEqual(started.get("/api/services/search", params={"q": "MRI knee"}).json()["results"][0]["code"],
                                 "73721")
                for _ in range(200):
                    if logs.records:
                        break
                    __import__("time").sleep(0.01)
            self.assertIn(said, logs.output[0])
            self.assertEqual(c.get("/api/services/moh_71550").status_code, 404)
            one = c.get("/api/services/svc_ecg", params={"tariffs": "true"}).json()
            self.assertEqual((one["code"], one["price_A"]), ("93000", None))
