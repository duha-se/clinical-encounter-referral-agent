"""Streamlit smoke tests: sign-in gate, language/RTL, navigation, sign-out.

Auto-skipped when streamlit is not installed. These drive the real ``app.py`` through
``streamlit.testing.v1.AppTest`` with demo modules and a temporary accounts file.
"""
from __future__ import annotations

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import auth
from i18n.loader import Translator

APP = Path(__file__).resolve().parents[1] / "app.py"
PW = "correct horse battery"


@unittest.skipUnless(importlib.util.find_spec("streamlit"), "streamlit not installed")
class AppSmokeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        auth.add_doctor(root / "doctors.json", "dr_smoke", PW, n=2**10)
        env = {"RAFIQ_DEMO": "1", "RAFIQ_AUDIT_DB": str(root / "audit.db"), "RAFIQ_AUDIO_ROOT": str(root),
               "RAFIQ_DOCTORS_FILE": str(root / "doctors.json"), "RAFIQ_AUTH_SECRET": "s" * 40}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def new_app(self):
        from streamlit.testing.v1 import AppTest
        import streamlit as st
        st.cache_resource.clear()
        return AppTest.from_file(str(APP), default_timeout=30)

    @staticmethod
    def css(at):
        return " ".join(str(m.value) for m in at.markdown)

    def sign_in(self, at, password=PW):
        at.text_input(key="login_id").input("dr_smoke")
        at.text_input(key="login_password").input(password)
        label = Translator(at.session_state["lang"]).t("login.submit")
        next(b for b in at.button if b.label == label).click()
        return at.run()

    def test_login_screen_renders_in_each_language_with_the_right_direction(self):
        at = self.new_app().run()
        self.assertFalse(at.exception, at.exception)
        self.assertIn("direction: rtl", self.css(at))  # Arabic is the default
        for lang, direction in (("en", "ltr"), ("he", "rtl"), ("ar", "rtl")):
            with self.subTest(lang):
                at.selectbox(key="lang_select").set_value(lang).run()
                self.assertFalse(at.exception, at.exception)
                self.assertIn(f"direction: {direction}", self.css(at))

    def test_nothing_patient_related_is_rendered_before_sign_in(self):
        at = self.new_app().run()
        self.assertEqual(len(at.radio), 0)  # no navigation until signed in
        self.assertNotIn("auth", at.session_state)

    def test_wrong_password_stays_signed_out(self):
        at = self.sign_in(self.new_app().run(), "not the password!!")
        self.assertFalse(at.exception, at.exception)
        self.assertTrue(at.error)
        self.assertNotIn("auth", at.session_state)

    def test_sign_in_navigate_and_sign_out(self):
        at = self.new_app()
        at.query_params["page"] = "referral"  # not allowed before approval
        at = self.sign_in(at.run())
        self.assertFalse(at.exception, at.exception)
        self.assertIn("auth", at.session_state)
        self.assertEqual(at.session_state["page"], "transcript")
        self.assertEqual(len(at.radio), 1)
        at.button(key="logout_button").click().run()
        self.assertNotIn("auth", at.session_state)
        self.assertEqual(len(at.radio), 0)


if __name__ == "__main__":
    unittest.main()
