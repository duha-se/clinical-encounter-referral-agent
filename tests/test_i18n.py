"""Tests for i18n.loader: catalog integrity, strict loading, safe substitution."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from core.orchestrator import State
from i18n.loader import (
    DEFAULT_LANGUAGE, LANGUAGES, MissingTranslation, TranslationLoadError, Translator,
    direction_of, escape_markdown, load_catalog, normalize_language, parity_report,
)

GUARDRAIL_CODES = ("schema_consistency", "draft_is_unapproved", "speaker_attribution",
                   "low_confidence_uncorrected", "referral_requires_approved_note")
STEP_CODES = ("invalid_audio_ref", "invalid_state", "invalid_decision", "unauthenticated",
              "unknown_segment", "module_failed", "unknown")


class CatalogIntegrityTests(unittest.TestCase):
    def test_all_languages_load_and_stay_in_sync(self):
        for lang in LANGUAGES:
            self.assertTrue(load_catalog(lang), lang)
        self.assertEqual(parity_report(), [])

    def test_required_keys_exist_in_every_language(self):
        required = [f"state.{s.value}" for s in State] + [f"reason.{c}" for c in GUARDRAIL_CODES + STEP_CODES]
        required += [f"nav.{p}" for p in ("transcript", "note", "referral", "audit")]
        required += [f"login.{k}" for k in ("title", "doctor_id", "password", "submit", "invalid_credentials", "locked",
                                            "service_unavailable", "expired", "no_doctors", "signed_in_as", "logout")]
        for lang in LANGUAGES:
            catalog = load_catalog(lang)
            self.assertEqual([k for k in required if k not in catalog], [], lang)

    def test_parity_report_detects_drift(self):
        cats = {"en": {"a": "x {n}", "b": "y"}, "ar": {"a": "x", "c": "z"}, "he": {"a": "x {n}", "b": "y"}}
        report = parity_report(cats)
        self.assertIn("ar: missing 'b'", report)
        self.assertIn("ar: extra 'c'", report)
        self.assertIn("ar: placeholders differ for 'a'", report)

    def test_catalog_is_read_only_and_language_whitelisted(self):
        with self.assertRaises(TypeError):
            load_catalog("en")["x"] = "y"  # type: ignore[index]
        for bad in ("../en", "fr", "", "en/../ar", None):
            with self.subTest(repr(bad)), self.assertRaises(ValueError):
                load_catalog(bad)  # type: ignore[arg-type]


class LoaderValidationTests(unittest.TestCase):
    def load(self, content: str | dict, name: str = "en.json"):
        with tempfile.TemporaryDirectory() as tmp:
            text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            (Path(tmp) / name).write_text(text, encoding="utf-8")
            return load_catalog("en", tmp)

    def test_valid_nested_file(self):
        self.assertEqual(dict(self.load({"a": {"b": "hello {name}"}, "c": "x"})), {"a.b": "hello {name}", "c": "x"})

    def test_rejected_files(self):
        long_text = "a" * 2001
        cases = {
            "invalid json": "{not json",
            "duplicate keys": '{"a": "x", "a": "y"}',
            "root list": "[]",
            "non-string leaf": {"a": 5},
            "null leaf": {"a": None},
            "list leaf": {"a": ["x"]},
            "empty string": {"a": ""},
            "too long": {"a": long_text},
            "angle brackets": {"a": "<script>alert(1)</script>"},
            "control char": {"a": "x\x00y"},
            "attribute placeholder": {"a": "{user.name}"},
            "positional placeholder": {"a": "{0}"},
            "stray brace": {"a": "oops }"},
            "unclosed brace": {"a": "{name"},
            "bad key case": {"Bad": "x"},
            "bad key dash": {"a": {"bad-key": "x"}},
            "key starts with digit": {"1a": "x"},
            "too deep": {"a": {"b": {"c": {"d": "x"}}}},
        }
        for label, content in cases.items():
            with self.subTest(label), self.assertRaises(TranslationLoadError):
                self.load(content)

    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(TranslationLoadError):
            load_catalog("en", tmp)

    def test_error_messages_do_not_echo_values(self):
        with self.assertRaises(TranslationLoadError) as ctx:
            self.load({"a": "<b>SECRET-VALUE</b>"})
        self.assertNotIn("SECRET", str(ctx.exception))


class LanguageHelpersTests(unittest.TestCase):
    def test_normalize_language(self):
        cases = {"ar": "ar", "AR": "ar", " he ": "he", "ar-PS": "ar", "he_IL": "he", "iw": "he", "EN-us": "en",
                 "ar\n": "ar", "fr": DEFAULT_LANGUAGE, "": DEFAULT_LANGUAGE, "../etc": DEFAULT_LANGUAGE,
                 "x" * 100: DEFAULT_LANGUAGE, None: DEFAULT_LANGUAGE, 5: DEFAULT_LANGUAGE, ("ar",): DEFAULT_LANGUAGE}
        for value, expected in cases.items():
            with self.subTest(repr(value)[:20]):
                self.assertEqual(normalize_language(value), expected)
        self.assertEqual(normalize_language("zz", default="en"), "en")

    def test_direction(self):
        self.assertEqual([direction_of(c) for c in ("ar", "he", "en", "iw", "bogus")], ["rtl", "rtl", "ltr", "rtl", "rtl"])

    def test_escape_markdown(self):
        self.assertEqual(escape_markdown("*bold* [x](y) `c` <b> a|b ~s~ _u_ \\"),
                         "\\*bold\\* \\[x\\](y) \\`c\\` \\<b\\> a\\|b \\~s\\~ \\_u\\_ \\\\")
        self.assertEqual(escape_markdown("line1\nline2\r\n- item"), "line1 line2 - item")
        self.assertEqual(len(escape_markdown("a" * 1000)), 500)
        self.assertEqual(escape_markdown(42), "42")


class TranslatorTests(unittest.TestCase):
    cats = {"en": {"greet": "Hello {name}", "only_en": "english only", "two": "{a} and {b}"},
            "ar": {"greet": "مرحبا {name}"}, "he": {}}

    def test_lookup_and_fallback_chain(self):
        ar = Translator("ar", catalogs=self.cats)
        self.assertEqual(ar.t("greet", name="سارة"), "مرحبا سارة")
        self.assertEqual(ar.t("only_en"), "english only")  # falls back to English
        self.assertEqual(ar.t("missing.key"), "missing.key")  # falls back to the key
        self.assertTrue(ar.has("only_en"))
        self.assertFalse(ar.has("missing.key"))
        self.assertFalse(ar.has(None))

    def test_strict_mode_raises(self):
        strict = Translator("ar", strict=True, catalogs=self.cats)
        with self.assertRaises(MissingTranslation):
            strict.t("missing.key")
        with self.assertRaises(MissingTranslation):
            strict.t("greet")  # parameter not supplied

    def test_missing_parameter_is_left_visible_when_not_strict(self):
        self.assertEqual(Translator("en", catalogs=self.cats).t("two", a="x"), "x and {b}")

    def test_parameters_are_escaped_and_cannot_inject_placeholders(self):
        tr = Translator("en", catalogs=self.cats)
        self.assertEqual(tr.t("greet", name="*Dr*\n[evil](http://x)"), "Hello \\*Dr\\* \\[evil\\](http://x)")
        self.assertEqual(tr.t("two", a="{b}", b="B"), "{b} and B")  # values are never substituted recursively
        self.assertEqual(tr.t("greet", name="x", unused="y"), "Hello x")

    def test_non_string_keys_are_safe(self):
        self.assertEqual(Translator("en", catalogs=self.cats).t(None), "")  # type: ignore[arg-type]

    def test_real_catalog_formatting(self):
        tr = Translator("he")
        self.assertEqual((tr.lang, tr.direction), ("he", "rtl"))
        self.assertIn("הביקור", tr.t("state.completed"))
        self.assertEqual(Translator("bogus").lang, DEFAULT_LANGUAGE)
        self.assertEqual(Translator("en").t("audit.chain_ok", count=3), "Audit chain verified (3 events).")


if __name__ == "__main__":
    unittest.main()
