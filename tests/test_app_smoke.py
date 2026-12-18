"""Streamlit smoke tests: language/RTL, navigation guard, doctor label.

Auto-skipped when streamlit is not installed. These drive the real ``app.py`` through
``streamlit.testing.v1.AppTest`` with demo modules and a temporary audit database.
"""
from __future__ import annotations

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parents[1] / "app.py"


@unittest.skipUnless(importlib.util.find_spec("streamlit"), "streamlit not installed")
class AppSmokeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {"RAFIQ_DEMO": "1", "RAFIQ_AUDIT_DB": str(Path(tmp.name) / "audit.db"), "RAFIQ_AUDIO_ROOT": tmp.name}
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

    def test_renders_directly_in_each_language_with_the_right_direction(self):
        at = self.new_app().run()
        self.assertFalse(at.exception, at.exception)
        self.assertIn("direction: rtl", self.css(at))  # Arabic is the default
        self.assertEqual(len(at.radio), 1)             # navigation is there, no sign-in step
        for lang, direction in (("en", "ltr"), ("he", "rtl"), ("ar", "rtl")):
            with self.subTest(lang):
                at.selectbox(key="lang_select").set_value(lang).run()
                self.assertFalse(at.exception, at.exception)
                self.assertIn(f"direction: {direction}", self.css(at))

    def test_unknown_query_page_falls_back(self):
        at = self.new_app()
        at.query_params["page"] = "referral"  # not allowed before approval
        at.run()
        self.assertFalse(at.exception, at.exception)
        self.assertEqual(at.session_state["page"], "demo")  # RAFIQ_DEMO=1: a fresh session opens on the demo page

    def test_doctor_label_is_sanitised(self):
        at = self.new_app().run()
        self.assertEqual(at.session_state["doctor_id"], "doctor")
        at.text_input(key="doctor_input").input("Dr. Levi <x>").run()
        self.assertFalse(at.exception, at.exception)
        self.assertEqual(at.session_state["doctor_id"], "Dr._Levi_x")


if __name__ == "__main__":
    unittest.main()
