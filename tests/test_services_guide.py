"""Tests for the Services Guide (Person 3): normalization, catalog, search and the referral agent.

The schema tests insert synthetic rows into empty temporary databases; they are
not catalog data and are never written to services_guide/services.db. The seed
tests check the real pilot catalog (built in a temporary directory, and the
committed services_guide/services.db opened read-only).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

import dataclasses

from services_guide import referral_agent, search_tool, seed_services
from services_guide.normalization import normalize
from services_guide.search_tool import (Catalog, CatalogError, NoteNotApprovedError, match_plan, search_services,
                                        select_service)
from services_guide.seed_services import SeedError, build_database, check_sqlite_version, open_build_connection


# --------------------------------------------------------------------------
# Normalization
# --------------------------------------------------------------------------
class NormalizationTests(unittest.TestCase):
    def test_lowercases_latin(self):
        self.assertEqual(normalize("Knee MRI"), "knee mri")

    def test_removes_arabic_diacritics_and_tatweel(self):
        self.assertEqual(normalize("رُكْبَةٌ"), normalize("ركبة"))
        self.assertEqual(normalize("مـــرض"), "مرض")
        self.assertEqual(normalize("شَدَّة"), "شده")

    def test_normalizes_alef_forms(self):
        for word in ("أشعة", "إشعة", "آشعة", "ٱشعة", "اشعة"):
            with self.subTest(word):
                self.assertEqual(normalize(word), "اشعه")

    def test_decomposed_hamza_matches_precomposed(self):
        self.assertEqual(normalize("أشعة"), normalize("أشعة"))

    def test_taa_marbuta_and_alef_maqsura(self):
        self.assertEqual(normalize("ركبة"), "ركبه")
        self.assertEqual(normalize("مستشفى"), "مستشفي")

    def test_hebrew_final_letters(self):
        pairs = {"ברך": "ברכ", "שלום": "שלומ", "אוזן": "אוזנ", "כף": "כפ", "ארץ": "ארצ"}
        for word, expected in pairs.items():
            with self.subTest(word):
                self.assertEqual(normalize(word), expected)

    def test_hebrew_niqqud_removed(self):
        pairs = {
            "בְּרֶךְ": "ברך",          # knee, with vowels and dagesh in the final kaf
            "שָׁלוֹם": "שלום",          # shin dot, qamats, holam
            "רוֹפֵא": "רופא",          # doctor
            "בְּדִיקַת דָּם": "בדיקת דם",  # blood test, two words
        }
        for pointed, plain in pairs.items():
            with self.subTest(plain):
                self.assertEqual(normalize(pointed), normalize(plain))

    def test_hebrew_cantillation_removed(self):
        self.assertEqual(normalize("בְּרֵאשִׁ֖ית"), normalize("בראשית"))

    def test_hebrew_presentation_form_with_dot_folds(self):
        self.assertEqual(normalize("שׁלום"), normalize("שלום"))  # U+FB2A = shin with shin dot

    def test_hebrew_maqaf_is_kept(self):
        self.assertIn("־", normalize("בית־חולים"))

    def test_hebrew_final_letters_and_niqqud_together(self):
        self.assertEqual(normalize("MRI בֶּרֶךְ"), "mri ברכ")

    def test_whitespace_trimmed_and_collapsed(self):
        self.assertEqual(normalize("  MRI \t  ركبة \n"), "mri ركبه")

    def test_mixed_language_queries_from_the_plan(self):
        self.assertEqual(normalize("MRI ركبة"), "mri ركبه")
        self.assertEqual(normalize("MRI ברך"), "mri ברכ")
        self.assertEqual(normalize("Knee MRI"), "knee mri")

    def test_arabic_presentation_forms_fold_to_base_letters(self):
        self.assertEqual(normalize("ﺭﻛﺒﺔ"), normalize("ركبة"))

    def test_idempotent_and_deterministic(self):
        for text in ("  أشعة رُكبة ", "MRI ברך", "Knee   MRI", "مستشفى"):
            with self.subTest(text):
                once = normalize(text)
                self.assertEqual(normalize(once), once)
                self.assertEqual(normalize(text), once)

    def test_empty_and_whitespace_only(self):
        self.assertEqual(normalize(""), "")
        self.assertEqual(normalize("   "), "")

    def test_rejects_non_strings(self):
        for bad in (None, 5, b"mri", ["mri"]):
            with self.subTest(repr(bad)), self.assertRaises(TypeError):
                normalize(bad)  # type: ignore[arg-type]


# --------------------------------------------------------------------------
# Catalog schema
# --------------------------------------------------------------------------
class CatalogSchemaTestCase(unittest.TestCase):
    """Builds an empty catalog in a temporary directory and opens a writable connection."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)  # registered first, so it runs after the connection closes
        self.dir = Path(tmp.name)
        self.db_path = build_database(self.dir / "services.db", seed=False)
        self.conn = open_build_connection(self.db_path)
        self.addCleanup(self.conn.close)

    # ---- insert helpers (parameterized) ------------------------------------
    def add_service(self, service_id="svc_test_a", name_ar="خدمة اختبار", name_he="שירות בדיקה",
                    name_en="Test service", category="imaging") -> None:
        self.conn.execute(
            "INSERT INTO services (service_id, name_ar, name_he, name_en, category) VALUES (?, ?, ?, ?, ?)",
            (service_id, name_ar, name_he, name_en, category),
        )

    def add_keyword(self, keyword="test", lang="en", service_id="svc_test_a", keyword_norm=None) -> None:
        norm = normalize(keyword) if keyword_norm is None else keyword_norm
        self.conn.execute(
            "INSERT INTO service_keywords (service_id, lang, keyword, keyword_norm) VALUES (?, ?, ?, ?)",
            (service_id, lang, keyword, norm),
        )

    def add_code(self, **overrides) -> None:
        row = {
            "service_id": "svc_test_a", "authority": "CLALIT", "issuer": None, "code": "TEST-001",
            "source_name": "Synthetic test source", "source_url": None, "verified_on": None,
            "verification_status": "unverified", "recorded_on": "2026-12-16",
        }
        row.update(overrides)
        self.conn.execute(
            "INSERT INTO service_codes (service_id, authority, issuer, code, source_name, source_url, "
            "verified_on, verification_status, recorded_on) VALUES (:service_id, :authority, :issuer, :code, "
            ":source_name, :source_url, :verified_on, :verification_status, :recorded_on)",
            row,
        )

    def assertRejected(self, fn, *args, **kwargs) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            fn(*args, **kwargs)

    def count(self, table: str) -> int:
        assert table in ("services", "service_keywords", "service_codes")
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


class DatabaseBuildTests(CatalogSchemaTestCase):
    def test_user_version_is_1(self):
        self.assertEqual(self.conn.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_journal_mode_is_delete_not_wal(self):
        self.assertEqual(self.conn.execute("PRAGMA journal_mode").fetchone()[0], "delete")

    def test_tables_are_strict_and_empty(self):
        strict = {row[1]: row[5] for row in self.conn.execute("PRAGMA table_list") if row[0] == "main"}
        for table in ("services", "service_keywords", "service_codes"):
            with self.subTest(table):
                self.assertEqual(strict.get(table), 1)
                self.assertEqual(self.count(table), 0)

    def test_expected_indexes(self):
        names = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        self.assertIn("uq_codes_authority_issuer_code", names)
        self.assertIn("idx_codes_service", names)
        self.assertNotIn("idx_keywords_norm", names)

    def test_build_connection_enforces_foreign_keys(self):
        self.assertEqual(self.conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_no_temporary_files_left_behind(self):
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["services.db"])

    def test_rebuild_replaces_existing_database(self):
        self.add_service()
        self.conn.close()
        build_database(self.db_path, seed=False)
        with closing(sqlite3.connect(self.db_path)) as fresh:
            self.assertEqual(fresh.execute("SELECT COUNT(*) FROM services").fetchone()[0], 0)

    def test_path_with_arabic_and_hebrew_characters(self):
        folder = self.dir / "بوتكامب שירות test"
        folder.mkdir()
        path = build_database(folder / "services.db")
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_locked_destination_gives_clear_error_and_cleans_up(self):
        with mock.patch.object(seed_services.os, "replace", side_effect=PermissionError(13, "locked")):
            with self.assertRaises(SeedError) as caught:
                build_database(self.db_path)
        self.assertIn("locked", str(caught.exception))
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["services.db"])

    def test_missing_destination_directory(self):
        with self.assertRaises(SeedError):
            build_database(self.dir / "missing" / "services.db")

    def test_old_sqlite_is_rejected(self):
        with self.assertRaises(SeedError):
            check_sqlite_version((3, 36, 9))
        check_sqlite_version((3, 37, 0))  # boundary is accepted

    def test_schema_cannot_be_created_twice(self):
        with self.assertRaises(sqlite3.OperationalError):
            seed_services.create_schema(self.conn)


class ServiceTableTests(CatalogSchemaTestCase):
    def test_valid_service_accepted(self):
        self.add_service()
        self.assertEqual(self.count("services"), 1)

    def test_name_of_exactly_200_characters_accepted(self):
        self.add_service(name_en="x" * 200)

    def test_invalid_service_ids_rejected(self):
        for bad in ("", "a" * 33, "svc mri", "svc/mri", "svc.mri", "שירות", "svc_٣", " svc"):
            with self.subTest(repr(bad)):
                self.assertRejected(self.add_service, service_id=bad)

    def test_duplicate_service_id_rejected(self):
        self.add_service()
        self.assertRejected(self.add_service)

    def test_empty_whitespace_padded_or_long_names_rejected(self):
        for field in ("name_ar", "name_he", "name_en"):
            for bad in ("", "   ", " MRI", "MRI ", "x" * 201):
                with self.subTest(field=field, value=repr(bad)):
                    self.assertRejected(self.add_service, **{field: bad})

    def test_null_name_rejected(self):
        self.assertRejected(self.add_service, name_he=None)

    def test_invalid_categories_rejected(self):
        for bad in ("radiology", "IMAGING", "", "lab "):
            with self.subTest(repr(bad)):
                self.assertRejected(self.add_service, category=bad)

    def test_all_allowed_categories_accepted(self):
        for i, category in enumerate(("imaging", "lab", "specialist", "procedure")):
            with self.subTest(category):
                self.add_service(service_id=f"svc_cat_{i}", category=category)


class KeywordTableTests(CatalogSchemaTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.add_service()

    def test_valid_keywords_in_all_languages(self):
        self.add_keyword("MRI ركبة", "ar")
        self.add_keyword("MRI ברך", "he")
        self.add_keyword("knee MRI", "en")
        self.assertEqual(self.count("service_keywords"), 3)

    def test_invalid_languages_rejected(self):
        for bad in ("fr", "AR", "arabic", ""):
            with self.subTest(repr(bad)):
                self.assertRejected(self.add_keyword, "mri", bad)

    def test_invalid_keyword_lengths_and_whitespace_rejected(self):
        for bad in ("", "   ", " mri", "mri ", "x" * 101):
            with self.subTest(repr(bad)):
                self.assertRejected(self.add_keyword, bad, "en", keyword_norm="mri")

    def test_invalid_keyword_norm_rejected(self):
        for bad in ("", " mri", "x" * 101):
            with self.subTest(repr(bad)):
                self.assertRejected(self.add_keyword, "mri", "en", keyword_norm=bad)

    def test_keyword_of_exactly_100_characters_accepted(self):
        self.add_keyword("x" * 100, "en")

    def test_duplicate_normalized_keyword_same_service_and_language_rejected(self):
        self.add_keyword("ركبة", "ar")
        self.assertRejected(self.add_keyword, "رُكبه", "ar")  # different spelling, same normalized form

    def test_same_normalized_keyword_allowed_across_languages_and_services(self):
        self.add_service(service_id="svc_test_b")
        self.add_keyword("MRI", "en")
        self.add_keyword("MRI", "he")
        self.add_keyword("MRI", "en", service_id="svc_test_b")
        self.assertEqual(self.count("service_keywords"), 3)

    def test_keyword_for_unknown_service_rejected(self):
        self.assertRejected(self.add_keyword, "mri", "en", service_id="svc_missing")


class CodeTableTests(CatalogSchemaTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.add_service()
        self.add_service(service_id="svc_test_b")

    def test_valid_codes_for_each_authority(self):
        self.add_code(authority="MOH", code="M-1")
        self.add_code(authority="CLALIT", code="C-1", verification_status="illustrative")
        self.add_code(authority="HOSPITAL", issuer="Synthetic Hospital", code="H-1")
        self.assertEqual(self.count("service_codes"), 3)

    def test_invalid_authorities_rejected(self):
        for bad in ("MoH", "moh", "CLALIT_X", "KUPAT", ""):
            with self.subTest(repr(bad)):
                self.assertRejected(self.add_code, authority=bad)

    def test_hospital_code_without_issuer_rejected(self):
        self.assertRejected(self.add_code, authority="HOSPITAL", issuer=None)

    def test_non_hospital_code_with_issuer_rejected(self):
        for authority in ("MOH", "CLALIT"):
            with self.subTest(authority):
                self.assertRejected(self.add_code, authority=authority, issuer="Synthetic Hospital")

    def test_empty_or_padded_issuers_rejected(self):
        for bad in ("", "   ", " Synthetic Hospital", "Synthetic Hospital "):
            with self.subTest(repr(bad)):
                self.assertRejected(self.add_code, authority="HOSPITAL", issuer=bad)

    def test_duplicate_code_with_null_issuer_rejected_across_services(self):
        for authority in ("MOH", "CLALIT"):
            with self.subTest(authority):
                self.add_code(authority=authority, code="DUP-1")
                self.assertRejected(self.add_code, authority=authority, code="DUP-1", service_id="svc_test_b")
                self.assertRejected(self.add_code, authority=authority, code="DUP-1")  # same service too

    def test_duplicate_hospital_code_same_issuer_rejected(self):
        self.add_code(authority="HOSPITAL", issuer="Synthetic Hospital", code="H-1")
        self.assertRejected(self.add_code, authority="HOSPITAL", issuer="Synthetic Hospital", code="H-1",
                            service_id="svc_test_b")

    def test_same_code_allowed_for_different_authorities_or_hospitals(self):
        self.add_code(authority="MOH", code="X-1")
        self.add_code(authority="CLALIT", code="X-1")
        self.add_code(authority="HOSPITAL", issuer="Synthetic Hospital A", code="X-1")
        self.add_code(authority="HOSPITAL", issuer="Synthetic Hospital B", code="X-1")
        self.assertEqual(self.count("service_codes"), 4)

    def test_service_may_have_several_codes_from_one_authority(self):
        self.add_code(authority="CLALIT", code="C-1")
        self.add_code(authority="CLALIT", code="C-2")
        self.assertEqual(self.count("service_codes"), 2)

    def test_invalid_code_formats_rejected(self):
        for bad in ("", "a b", "a" * 33, "קוד", "12/34", "٣٤٥", "C-1\n"):
            with self.subTest(repr(bad)):
                self.assertRejected(self.add_code, code=bad)

    def test_code_of_exactly_32_characters_accepted(self):
        self.add_code(code="A" * 32)

    def test_empty_or_padded_source_name_rejected(self):
        for bad in ("", "  ", " Source", "Source "):
            with self.subTest(repr(bad)):
                self.assertRejected(self.add_code, source_name=bad)

    def test_non_https_source_url_rejected(self):
        for bad in ("http://example.org", "example.org", "ftp://example.org"):
            with self.subTest(bad):
                self.assertRejected(self.add_code, source_url=bad)

    def test_verified_code_requires_url_and_date(self):
        verified = {"authority": "MOH", "verification_status": "verified"}
        self.assertRejected(self.add_code, **verified, source_url=None, verified_on="2026-12-01")
        self.assertRejected(self.add_code, **verified, source_url="https://example.org/list", verified_on=None)
        self.assertRejected(self.add_code, **verified, source_url=None, verified_on=None)
        self.add_code(**verified, source_url="https://example.org/list", verified_on="2026-12-01")
        self.assertEqual(self.count("service_codes"), 1)

    def test_illustrative_or_unverified_code_with_verification_date_rejected(self):
        for status in ("illustrative", "unverified"):
            with self.subTest(status):
                self.assertRejected(self.add_code, verification_status=status, verified_on="2026-12-01")

    def test_illustrative_and_unverified_codes_without_url_or_date_accepted(self):
        self.add_code(verification_status="illustrative", code="C-1")
        self.add_code(verification_status="unverified", code="C-2", source_url="https://example.org/where-we-looked")
        self.assertEqual(self.count("service_codes"), 2)

    def test_invalid_verification_status_rejected(self):
        for bad in ("Verified", "pending", ""):
            with self.subTest(repr(bad)):
                self.assertRejected(self.add_code, verification_status=bad)

    def test_invalid_dates_rejected(self):
        bad_dates = ("2026-02-30", "2026-13-01", "2026-1-5", "2026/01/05", "2026-12-15 10:00",
                     "2026-12-15T10:00:00Z", " 2026-12-15", "2026-12-15 ", "15-12-2026", "", "yesterday")
        for bad in bad_dates:
            with self.subTest(field="verified_on", value=repr(bad)):
                self.assertRejected(self.add_code, authority="MOH", verification_status="verified",
                                    source_url="https://example.org/list", verified_on=bad)
            with self.subTest(field="recorded_on", value=repr(bad)):
                self.assertRejected(self.add_code, recorded_on=bad)

    def test_leap_day_accepted_only_in_leap_years(self):
        self.add_code(code="C-1", recorded_on="2024-02-29")
        self.assertRejected(self.add_code, code="C-2", recorded_on="2026-02-29")

    def test_recorded_on_is_required(self):
        self.assertRejected(self.add_code, recorded_on=None)

    def test_code_for_unknown_service_rejected(self):
        self.assertRejected(self.add_code, service_id="svc_missing")


class ForeignKeyTests(CatalogSchemaTestCase):
    def test_deleting_a_service_cascades_to_keywords_and_codes(self):
        self.add_service()
        self.add_keyword("mri", "en")
        self.add_code()
        self.conn.execute("DELETE FROM services WHERE service_id = ?", ("svc_test_a",))
        self.assertEqual((self.count("service_keywords"), self.count("service_codes")), (0, 0))

    def test_foreign_key_check_is_clean(self):
        self.add_service()
        self.add_keyword("mri", "en")
        self.add_code()
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])


# --------------------------------------------------------------------------
# Seed data: the ten pilot services + knee MRI and knee X-ray (P2 demo plan)
# --------------------------------------------------------------------------
# The approved list: service_id -> MoH tariff code (checked against both MoH files).
APPROVED_MOH_CODES = {
    "svc_eeg": "95812",
    "svc_eeg_sleep": "95822",
    "svc_mri_brain": "70551",
    "svc_ct": "L1039",
    "svc_duplex_neck_arteries": "93880",
    "svc_echo_tte_adult": "93307",
    "svc_colonoscopy_diag": "L5378",
    "svc_mammography_bilat": "77056",
    "svc_us_abdomen": "76700",
    "svc_ecg": "93000",
    "svc_mri_knee": "73721",    # general lower-extremity joints MRI (no knee-specific code exists)
    "svc_xray_knee": "73560",
}
EXPECTED_KEYWORD_COUNT = 77 + 10 + 10
COMMITTED_DB = Path(seed_services.__file__).resolve().parent / "services.db"

CATALOG_QUERIES = (
    "SELECT service_id, name_ar, name_he, name_en, category FROM services ORDER BY service_id",
    "SELECT service_id, lang, keyword, keyword_norm FROM service_keywords "
    "ORDER BY service_id, lang, keyword_norm",
    "SELECT service_id, authority, issuer, code, source_name, source_url, verified_on, "
    "verification_status, recorded_on FROM service_codes ORDER BY authority, code",
)


def read_catalog(conn: sqlite3.Connection) -> list[list[tuple]]:
    return [conn.execute(q).fetchall() for q in CATALOG_QUERIES]


class SeedDataTests(unittest.TestCase):
    """The seeded catalog, built fresh in a temporary directory."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_path = build_database(Path(tmp.name) / "services.db")
        self.conn = open_build_connection(self.db_path)
        self.addCleanup(self.conn.close)

    def rows(self, sql: str, params=()) -> list[tuple]:
        return self.conn.execute(sql, params).fetchall()

    def test_counts(self):
        self.assertEqual(self.rows("SELECT COUNT(*) FROM services")[0][0], len(APPROVED_MOH_CODES))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM service_codes")[0][0], len(APPROVED_MOH_CODES))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM service_keywords")[0][0], EXPECTED_KEYWORD_COUNT)

    def test_service_to_moh_code_mapping_is_exactly_the_approved_list(self):
        mapping = dict(self.rows("SELECT service_id, code FROM service_codes WHERE authority = 'MOH'"))
        self.assertEqual(mapping, APPROVED_MOH_CODES)

    def test_codes_are_unique(self):
        codes = [r[0] for r in self.rows("SELECT code FROM service_codes")]
        self.assertEqual(len(codes), len(set(codes)))

    def test_every_code_is_moh_only_and_unverified_without_invented_evidence(self):
        for row in self.rows("SELECT authority, issuer, source_name, source_url, verified_on, "
                             "verification_status, recorded_on FROM service_codes"):
            with self.subTest(row=row):
                self.assertEqual(row, ("MOH", None, seed_services.MOH_SOURCE_NAME, None, None,
                                       "unverified", "2026-12-16"))

    def test_no_clalit_or_hospital_codes(self):
        self.assertEqual(self.rows("SELECT COUNT(*) FROM service_codes WHERE authority <> 'MOH'")[0][0], 0)

    def test_excluded_neighbour_codes_are_absent(self):
        # 45378 (colonoscopy, population at risk) excluded by decision 1; L1040 CTA,
        # L3307 child echo and L0551 contrast brain MRI are different services.
        for code in ("45378", "L1040", "L3307", "L0551"):
            with self.subTest(code):
                self.assertEqual(self.rows("SELECT COUNT(*) FROM service_codes WHERE code = ?", (code,))[0][0], 0)

    def test_every_service_has_one_code_and_keywords_in_all_three_languages(self):
        for (service_id,) in self.rows("SELECT service_id FROM services"):
            with self.subTest(service_id):
                n_codes = self.rows("SELECT COUNT(*) FROM service_codes WHERE service_id = ?", (service_id,))[0][0]
                langs = {r[0] for r in self.rows(
                    "SELECT DISTINCT lang FROM service_keywords WHERE service_id = ?", (service_id,))}
                self.assertEqual(n_codes, 1)
                self.assertEqual(langs, {"ar", "he", "en"})

    def test_keyword_norm_matches_normalize(self):
        for keyword, keyword_norm in self.rows("SELECT keyword, keyword_norm FROM service_keywords"):
            with self.subTest(keyword):
                self.assertEqual(keyword_norm, normalize(keyword))

    def test_conflicting_generic_terms_are_not_keywords(self):
        # A bare "MRI" would send "knee MRI" to brain MRI; "CTA" has its own code (L1040).
        norms = {r[0] for r in self.rows("SELECT keyword_norm FROM service_keywords")}
        for term in ("mri", "cta", "ct angiography", "ct אנגיוגרפיה"):
            with self.subTest(term):
                self.assertNotIn(normalize(term), norms)

    def test_relational_integrity(self):
        self.assertEqual(self.rows("PRAGMA foreign_key_check"), [])
        self.assertEqual(self.rows("PRAGMA integrity_check"), [("ok",)])
        orphans = self.rows(
            "SELECT COUNT(*) FROM service_keywords k LEFT JOIN services s USING (service_id) "
            "WHERE s.service_id IS NULL")[0][0]
        orphans += self.rows(
            "SELECT COUNT(*) FROM service_codes c LEFT JOIN services s USING (service_id) "
            "WHERE s.service_id IS NULL")[0][0]
        self.assertEqual(orphans, 0)

    def test_build_is_reproducible(self):
        with tempfile.TemporaryDirectory() as other:
            second = build_database(Path(other) / "services.db")
            with closing(sqlite3.connect(second)) as conn2:
                self.assertEqual(read_catalog(conn2), read_catalog(self.conn))

    def test_duplicate_code_in_seed_data_rolls_back_everything(self):
        with tempfile.TemporaryDirectory() as other:
            path = build_database(Path(other) / "services.db", seed=False)
            broken = (dict(seed_services.SERVICES[0]),
                      dict(seed_services.SERVICES[1], moh_code=seed_services.SERVICES[0]["moh_code"]))
            with closing(open_build_connection(path)) as conn:
                with self.assertRaises(sqlite3.IntegrityError):
                    seed_services.insert_seed_data(conn, broken)
                self.assertFalse(conn.in_transaction)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM services").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM service_keywords").fetchone()[0], 0)


class CommittedDatabaseTests(unittest.TestCase):
    """services_guide/services.db must exist and match what the seed script builds."""

    def test_committed_database_matches_seed_script(self):
        self.assertTrue(COMMITTED_DB.is_file(), "run: python -m services_guide.seed_services")
        uri = COMMITTED_DB.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as committed:
            self.assertEqual(committed.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(committed.execute("PRAGMA journal_mode").fetchone()[0], "delete")
            with tempfile.TemporaryDirectory() as tmp:
                fresh_path = build_database(Path(tmp) / "services.db")
                with closing(sqlite3.connect(fresh_path)) as fresh:
                    self.assertEqual(read_catalog(committed), read_catalog(fresh))


# --------------------------------------------------------------------------
# Search (Phase 4)
# --------------------------------------------------------------------------
class SearchTestCase(unittest.TestCase):
    catalog: Catalog

    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = Catalog.load(COMMITTED_DB)

    def search(self, query: str) -> dict:
        return search_services(query, self.catalog)

    def assertFinds(self, query: str, service_id: str) -> dict:
        result = self.search(query)
        self.assertEqual(result["status"], "found", f"{query!r} -> {result}")
        self.assertEqual([m["service_id"] for m in result["matches"]][:1], [service_id], query)
        return result

    def assertNeedsReview(self, query: str, service_id: str, reason_code: str) -> None:
        result = self.search(query)
        self.assertEqual(result["status"], "needs_review", f"{query!r} -> {result}")
        self.assertNotIn(service_id, [m["service_id"] for m in result["matches"]], query)
        reasons = {(e["service_id"], e["reason_code"]) for e in result["excluded"]}
        self.assertIn((service_id, reason_code), reasons, query)

    def assertNotFound(self, query: str) -> None:
        self.assertEqual(self.search(query),
                         {"status": "not_found", "matches": [], "candidates": [], "excluded": []}, query)


class ManualSearchTests(SearchTestCase):
    def test_arabic_queries(self):
        cases = {"رنين دماغ": "svc_mri_brain", "تخطيط قلب": "svc_ecg", "تنظير قولون": "svc_colonoscopy_diag",
                 "ماموغرافيا": "svc_mammography_bilat", "إيكو قلب": "svc_echo_tte_adult"}
        for query, service_id in cases.items():
            with self.subTest(query):
                self.assertFinds(query, service_id)

    def test_hebrew_queries(self):
        cases = {"MRI מוח": "svc_mri_brain", "קולונוסקופיה": "svc_colonoscopy_diag",
                 "אולטרסאונד בטן": "svc_us_abdomen", "דופלקס עורקי הצוואר": "svc_duplex_neck_arteries",
                 "EEG בשינה": "svc_eeg_sleep"}
        for query, service_id in cases.items():
            with self.subTest(query):
                self.assertFinds(query, service_id)

    def test_english_queries_any_case(self):
        cases = {"Brain MRI": "svc_mri_brain", "ECG": "svc_ecg", "mammogram": "svc_mammography_bilat",
                 "ABDOMINAL ULTRASOUND": "svc_us_abdomen", "sleep EEG": "svc_eeg_sleep", "CT scan": "svc_ct"}
        for query, service_id in cases.items():
            with self.subTest(query):
                self.assertFinds(query, service_id)

    def test_official_service_names_are_searchable(self):
        for service in self.catalog.services:
            for lang, name in service.name.items():
                with self.subTest(service=service.service_id, lang=lang):
                    result = self.assertFinds(name, service.service_id)
                    self.assertEqual(result["matches"][0]["score"], search_tool.SCORE_EXACT_FULL)

    def test_arabic_diacritics_and_letter_forms_do_not_matter(self):
        self.assertFinds("رَنِينُ الدِّمَاغ", "svc_mri_brain")      # diacritics + definite article
        self.assertFinds("التراساوند بطن", "svc_us_abdomen")       # alef without hamza
        self.assertFinds("تنظـــير قولون", "svc_colonoscopy_diag")  # tatweel

    def test_hebrew_niqqud_and_prefixes_do_not_matter(self):
        self.assertFinds("אָקוֹ לֵב", "svc_echo_tte_adult")
        self.assertFinds("הַמָּמוֹגְרַפְיָה", "svc_mammography_bilat")   # niqqud + definite article ה
        self.assertFinds("EEG בְּשֵׁינָה", "svc_eeg_sleep")

    def test_synonyms(self):
        cases = {"EKG": "svc_ecg", 'אק"ג': "svc_ecg", "א.ק.ג": "svc_ecg", "electrocardiogram": "svc_ecg",
                 "صورة تلفزيون للبطن": "svc_us_abdomen", "carotid duplex": "svc_duplex_neck_arteries",
                 "دوبلكس كاروتيد": "svc_duplex_neck_arteries", "דופלקס צואר": "svc_duplex_neck_arteries",
                 "صورة طبقية": "svc_ct", "סי טי": "svc_ct", "head MRI": "svc_mri_brain"}
        for query, service_id in cases.items():
            with self.subTest(query):
                self.assertFinds(query, service_id)

    def test_partial_typing_gives_candidates_only(self):
        for query in ("mammo", "ממוג", "colono", "MRI"):
            with self.subTest(query):
                result = self.search(query)
                self.assertEqual((result["status"], result["matches"]), ("candidates", []))
        self.assertNotFound("ec")    # too short

    def test_not_found(self):
        for query in ("MRI shoulder", "MRI כתף", "MRI كتف", "blood test", "בדיקת דם", "فحص دم",
                      "CTA", "chest X-ray", "", "   ", "!!!"):
            with self.subTest(query):
                self.assertNotFound(query)

    def test_several_services_in_one_text(self):
        result = self.search("ECG and echo")
        self.assertEqual(result["status"], "found")
        self.assertEqual({m["service_id"] for m in result["matches"]}, {"svc_ecg", "svc_echo_tte_adult"})

    def test_rejects_non_strings_and_overlong_queries(self):
        with self.assertRaises(TypeError):
            self.search(None)
        with self.assertRaises(ValueError):
            self.search("ECG " * 600)


class ConflictRuleTests(SearchTestCase):
    def test_brain_mri_without_contrast_never_matches_contrast_requests(self):
        for query in ("brain MRI with contrast", "brain MRI gadolinium", "MRI מוח עם חומר ניגוד",
                      "MRI دماغ مع صبغة", "رنين دماغ بمادة تباين"):
            with self.subTest(query):
                self.assertNeedsReview(query, "svc_mri_brain", "contrast_requested")

    def test_brain_mri_explicitly_without_contrast_still_matches(self):
        for query in ("brain MRI without contrast", "MRI מוח ללא חומר ניגוד", "MRI دماغ بدون صبغة",
                      "Brain/brain stem MRI, without contrast material"):
            with self.subTest(query):
                self.assertFinds(query, "svc_mri_brain")

    def test_general_ct_never_matches_ct_with_a_specific_code(self):
        for query in ("CT angiography", "CT angio", "CT urography", "CT בהרדמה כללית",
                      "CT אנגיוגרפיה", "صورة طبقية تخدير عام", "virtual colonoscopy CT"):
            with self.subTest(query):
                self.assertNeedsReview(query, "svc_ct", "specific_ct_code")

    def test_diagnostic_colonoscopy_never_matches_population_at_risk(self):
        for query in ("colonoscopy population at risk", "colonoscopy high risk",
                      "קולונוסקופיה לאוכלוסיה בסיכון", "تنظير قولون لمريض عالي الخطورة",
                      "colonoscopy with polypectomy"):
            with self.subTest(query):
                self.assertNeedsReview(query, "svc_colonoscopy_diag", "colonoscopy_variant")

    def test_adult_tte_never_matches_child_echo(self):
        for query in ("echo for a child", "pediatric echocardiogram", "אקו לב לילד", "אקו לב לתינוק",
                      "إيكو قلب لطفل", "إيكو قلب للأطفال"):
            with self.subTest(query):
                self.assertNeedsReview(query, "svc_echo_tte_adult", "pediatric_echo")

    def test_adult_tte_never_matches_other_echo_types(self):
        for query in ("TEE echo", "stress echo", "אקו לב במאמץ"):
            with self.subTest(query):
                self.assertNeedsReview(query, "svc_echo_tte_adult", "other_echo_type")

    def test_regular_eeg_never_matches_extended_or_24_hour_monitoring(self):
        for query in ("EEG extended monitoring", "EEG 24 hours", "EEG 24h", "video EEG",
                      "EEG ניטור 24 שעות", "EEG מעקב רציף", "تخطيط دماغ 24 ساعة", "تخطيط دماغ متواصل"):
            with self.subTest(query):
                self.assertNeedsReview(query, "svc_eeg", "eeg_variant")

    def test_sleep_eeg_with_monitoring_also_needs_review(self):
        self.assertNeedsReview("sleep EEG 24 hours", "svc_eeg_sleep", "eeg_variant")

    def test_sleep_request_goes_to_sleep_eeg_not_regular_eeg(self):
        for query in ("sleep EEG", "EEG בשינה", "تخطيط دماغ بالنوم"):
            with self.subTest(query):
                result = self.assertFinds(query, "svc_eeg_sleep")
                self.assertEqual([m["service_id"] for m in result["matches"]], ["svc_eeg_sleep"])
                self.assertEqual(result["excluded"], [])

    def test_eeg_for_follow_up_is_not_blocked(self):
        self.assertFinds("EEG למעקב", "svc_eeg")  # מעקב alone means follow-up, not monitoring

    def test_abdominal_us_never_matches_aortic_aneurysm_screening(self):
        for query in ("abdominal ultrasound aortic aneurysm", "abdominal US AAA screening",
                      "US בטן לשלילת מפרצת אאורטה", "ألتراساوند بطن تمدد الشريان الأبهر"):
            with self.subTest(query):
                self.assertNeedsReview(query, "svc_us_abdomen", "aortic_aneurysm_screening")

    def test_other_variant_rules(self):
        self.assertNeedsReview("holter ECG", "svc_ecg", "ecg_variant")
        self.assertNeedsReview("mammography biopsy", "svc_mammography_bilat", "mammography_variant")
        self.assertNeedsReview("carotid duplex unilateral", "svc_duplex_neck_arteries", "unilateral_requested")

    def test_excluded_services_never_carry_codes(self):
        result = self.search("brain MRI with contrast and CT angiography")
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(len(result["excluded"]), 2)
        for entry in result["excluded"]:
            self.assertNotIn("codes", entry)
            self.assertNotIn("code", entry)

    def test_unresolved_conflict_flags_the_whole_result_even_with_other_matches(self):
        result = self.search("ECG and brain MRI with contrast")
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual([m["service_id"] for m in result["matches"]], ["svc_ecg"])
        self.assertEqual([e["service_id"] for e in result["excluded"]], ["svc_mri_brain"])


class SearchResultIntegrityTests(SearchTestCase):
    QUERIES = ("رنين دماغ", "MRI מוח", "ECG and echo", "mammo", "CT ראש", "sleep EEG", "colonoscopy",
               "US בטן", "carotid duplex", "brain MRI with contrast", "MRI shoulder", "MRI knee")

    def db_codes(self) -> set[tuple]:
        uri = COMMITTED_DB.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            return set(conn.execute(
                "SELECT service_id, authority, code, verification_status FROM service_codes").fetchall())

    def test_results_contain_only_codes_from_the_database(self):
        known = self.db_codes()
        for query in self.QUERIES:
            for match in self.search(query)["matches"]:
                for code in match["codes"]:
                    with self.subTest(query=query, code=code["code"]):
                        row = (match["service_id"], code["authority"], code["code"], code["verification_status"])
                        self.assertIn(row, known)

    def test_result_shape(self):
        match = self.search("ECG")["matches"][0]
        self.assertEqual(set(match), {"service_id", "name", "category", "codes", "score", "match_type",
                                      "matched_field", "matched_lang", "matched_term", "reason",
                                      "matched_parts"})
        self.assertEqual(set(match["name"]), {"ar", "he", "en"})
        self.assertEqual(match["codes"], [{
            "authority": "MOH", "code": "93000", "verification_status": "unverified",
            "source_name": seed_services.MOH_SOURCE_NAME, "source_url": None, "verified_on": None}])
        json.dumps(self.search("ECG and brain MRI with contrast"))  # JSON-serializable

    def test_moh_codes_are_never_labelled_as_clalit(self):
        for query in self.QUERIES:
            text = json.dumps(self.search(query)).lower()
            with self.subTest(query):
                self.assertNotIn("clalit", text)

    def test_modifying_a_result_does_not_change_the_catalog(self):
        first = self.search("ECG")
        first["matches"][0]["codes"][0]["code"] = "HACKED"
        first["matches"][0]["name"]["en"] = "HACKED"
        again = self.search("ECG")["matches"][0]
        self.assertEqual((again["codes"][0]["code"], again["name"]["en"]),
                         ("93000", "ECG (Electrocardiogram), including interpretation and report"))


class ReadOnlyCatalogTests(unittest.TestCase):
    def test_database_file_is_unchanged_by_loading_and_searching(self):
        before = (hashlib.sha256(COMMITTED_DB.read_bytes()).hexdigest(), COMMITTED_DB.stat().st_mtime_ns)
        catalog = Catalog.load(COMMITTED_DB)
        for query in ("ECG", "רנין", "brain MRI with contrast", "MRI shoulder", "MRI knee"):
            search_services(query, catalog)
        after = (hashlib.sha256(COMMITTED_DB.read_bytes()).hexdigest(), COMMITTED_DB.stat().st_mtime_ns)
        self.assertEqual(before, after)
        self.assertEqual(sorted(p.name for p in COMMITTED_DB.parent.glob("services.db*")), ["services.db"])

    def test_catalog_is_opened_read_only_and_closed(self):
        real_connect = sqlite3.connect
        opened = []

        def spy(*args, **kwargs):
            conn = real_connect(*args, **kwargs)
            opened.append((args, kwargs, conn))
            return conn

        with mock.patch.object(search_tool.sqlite3, "connect", side_effect=spy):
            Catalog.load(COMMITTED_DB)
        self.assertEqual(len(opened), 1)
        args, kwargs, conn = opened[0]
        self.assertTrue(args[0].endswith("?mode=ro"))
        self.assertTrue(kwargs.get("uri"))
        with self.assertRaises(sqlite3.ProgrammingError):  # already closed
            conn.execute("SELECT 1")

    def test_a_read_only_connection_cannot_write(self):
        uri = COMMITTED_DB.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("DELETE FROM services")

    def test_missing_or_wrong_version_database_raises_catalog_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(CatalogError):
                Catalog.load(Path(tmp) / "missing.db")
            path = build_database(Path(tmp) / "services.db")
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("PRAGMA user_version = 99")
            with self.assertRaises(CatalogError):
                Catalog.load(path)

    def test_importing_the_module_does_not_open_the_database(self):
        # core/wiring.py imports the module at startup; the catalog must load lazily.
        code = ("import sqlite3\n"
                "def refuse(*a, **k): raise AssertionError('database opened at import')\n"
                "sqlite3.connect = refuse\n"
                "import services_guide.search_tool as s\n"
                "assert s.default_catalog.cache_info().currsize == 0\n")
        done = subprocess.run([sys.executable, "-c", code], cwd=COMMITTED_DB.parent.parent,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)


# --------------------------------------------------------------------------
# Test notes follow whichever note.schema.json version is checked out
# --------------------------------------------------------------------------
# The Jana branch carries note schema v1.0, while main has v1.1 (schema_version
# "1.1"; a "suggestion" statement then requires "references" and may carry
# "review_status"). Test notes are adapted to the local schema so the same
# tests run on both. Only test data changes; the module is untouched.
NOTE_SCHEMA = json.loads((COMMITTED_DB.parent.parent / "schemas" / "note.schema.json").read_text(encoding="utf-8"))
NOTE_SCHEMA_VERSION = NOTE_SCHEMA["properties"]["schema_version"]["const"]


def _statement_properties(node) -> dict:
    """The properties of the statement object in note.schema.json (the object that defines "kind")."""
    if isinstance(node, dict):
        props = node.get("properties")
        if isinstance(props, dict) and "kind" in props:
            return props
        children = node.values()
    elif isinstance(node, list):
        children = node
    else:
        return {}
    for child in children:
        found = _statement_properties(child)
        if found:
            return found
    return {}


SUGGESTIONS_NEED_REVIEW_FIELDS = "references" in _statement_properties(NOTE_SCHEMA)
# Same synthetic placeholder as the team fixtures on main (tests/fixtures.py); not a real reference.
SYNTHETIC_REFERENCE = "[synthetic] clinical guideline placeholder"
# "accepted": a note can be approved only after its suggestions are reviewed, and the
# Services Guide must ignore an AI suggestion even when the doctor accepted it.
SUGGESTION_REVIEW_STATUS = "accepted"


def to_local_note_schema(note: dict) -> dict:
    """A copy of a synthetic note in the format of the checked-out note.schema.json."""
    note = json.loads(json.dumps(note))
    note["schema_version"] = NOTE_SCHEMA_VERSION
    if SUGGESTIONS_NEED_REVIEW_FIELDS:
        for section in note["sections"]:
            for statement in section["statements"]:
                if statement.get("kind") == "suggestion":
                    statement.setdefault("references", [SYNTHETIC_REFERENCE])
                    statement.setdefault("review_status", SUGGESTION_REVIEW_STATUS)
    return note


def local_scenario(scenario: dict) -> dict:
    """A copy of a scenario whose note follows the checked-out note.schema.json."""
    scenario = json.loads(json.dumps(scenario))
    if scenario.get("note") is not None:
        scenario["note"] = to_local_note_schema(scenario["note"])
    return scenario


def approved_note(plan: list[tuple[str, str]], other_sections: list[dict] | None = None,
                  status: str = "approved") -> dict:
    """A synthetic note; plan is a list of (kind, text)."""
    note = {
        "schema_version": NOTE_SCHEMA_VERSION, "encounter_id": "enc_test", "language": "he", "status": status,
        "sections": (other_sections or []) + [{"name": "plan", "statements": [
            {"id": 10 + i, "text": text, "kind": kind, "source_ids": [] if kind == "suggestion" else [1]}
            for i, (kind, text) in enumerate(plan)]}],
    }
    if status != "draft":
        note["approval"] = {"decided_by": "dr_test", "decided_at": "2026-12-16T10:00:00Z"}
    return to_local_note_schema(note)


class PlanMatchingTests(SearchTestCase):
    def plan(self, note: dict) -> dict:
        return match_plan(note, self.catalog)

    def test_services_written_by_the_doctor_are_matched(self):
        result = self.plan(approved_note([("doctor_statement", 'אק"ג ואקו לב'),
                                          ("doctor_statement", "MRI מוח ללא חומר ניגוד")]))
        self.assertEqual(result["status"], "found")
        self.assertEqual({m["service_id"]: m["statement_ids"] for m in result["matches"]},
                         {"svc_ecg": [10], "svc_echo_tte_adult": [10], "svc_mri_brain": [11]})

    def test_the_team_demo_plan_finds_knee_mri_and_nothing_else(self):
        # "referral to orthopedics" has no catalog service: it is not guessed.
        result = self.plan(approved_note([("doctor_statement", "MRI של הברך והפניה לאורתופד")]))
        self.assertEqual([(m["service_id"], m["statement_ids"]) for m in result["matches"]], [("svc_mri_knee", [10])])
        self.assertEqual((result["status"], result["excluded"]), ("found", []))

    def test_a_service_outside_the_catalog_finds_nothing_rather_than_guessing(self):
        result = self.plan(approved_note([("doctor_statement", "MRI של הכתף והפניה לאורתופד")]))
        self.assertEqual(result, {"status": "not_found", "matches": [], "excluded": [], "statements_checked": 1})

    def test_ai_suggestions_and_patient_statements_are_ignored(self):
        result = self.plan(approved_note([("suggestion", "ECG"), ("patient_statement", "בקשה ל-CT")]))
        self.assertEqual((result["status"], result["statements_checked"]), ("not_found", 0))

    def test_other_sections_are_ignored(self):
        history = [{"name": "history", "statements": [
            {"id": 1, "text": "ECG last year was normal", "kind": "doctor_statement", "source_ids": [1]}]}]
        result = self.plan(approved_note([("doctor_statement", "המשך מעקב")], history))
        self.assertEqual(result["status"], "not_found")

    def test_no_service_is_inferred_from_symptoms(self):
        result = self.plan(approved_note([("doctor_statement", "chest pain, palpitations, rule out arrhythmia")]))
        self.assertEqual(result["status"], "not_found")

    def test_negated_statement_needs_review_and_has_no_match(self):
        for text in ("לא נדרש CT", "no need for colonoscopy", "لا داعي لتخطيط قلب"):
            with self.subTest(text):
                result = self.plan(approved_note([("doctor_statement", text)]))
                self.assertEqual(result["status"], "needs_review")
                self.assertEqual(result["matches"], [])
                self.assertEqual(result["excluded"][0]["reason_code"], "negated_statement")
                self.assertNotIn("codes", result["excluded"][0])

    def test_conflicts_in_the_plan_need_review(self):
        result = self.plan(approved_note([("doctor_statement", "אקו לב לילד")]))
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["excluded"][0]["statement_id"], 10)

    def test_unapproved_notes_are_rejected(self):
        for status in ("draft", "rejected"):
            with self.subTest(status):
                with self.assertRaises(NoteNotApprovedError):
                    self.plan(approved_note([("doctor_statement", "ECG")], status=status))
        note = approved_note([("doctor_statement", "ECG")])
        del note["approval"]
        with self.assertRaises(NoteNotApprovedError):
            self.plan(note)

    def test_plan_never_uses_partial_matching(self):
        result = self.plan(approved_note([("doctor_statement", "mammo")]))
        self.assertEqual((result["status"], result["matches"]), ("not_found", []))
        self.assertNotIn("candidates", result)

    def test_cta_in_the_plan_is_not_found_without_any_code(self):
        result = self.plan(approved_note([("doctor_statement", "CTA")]))
        self.assertEqual(result, {"status": "not_found", "matches": [], "excluded": [], "statements_checked": 1})


class PartialCandidateTests(SearchTestCase):
    """Update decision 3: partial typing gives candidates, never a confirmed match."""

    def test_partial_results_are_candidates_not_found(self):
        result = self.search("mammo")
        self.assertEqual(result["status"], "candidates")
        self.assertEqual(result["matches"], [])
        self.assertEqual([c["service_id"] for c in result["candidates"]], ["svc_mammography_bilat"])

    def test_candidates_carry_no_codes_and_require_selection(self):
        candidate = self.search("mammo")["candidates"][0]
        self.assertNotIn("codes", candidate)
        self.assertNotIn("code", candidate)
        self.assertIs(candidate["requires_doctor_selection"], True)
        self.assertEqual((candidate["match_type"], candidate["score"]), ("prefix", search_tool.SCORE_PARTIAL))

    def test_exact_matches_are_never_reported_as_candidates(self):
        result = self.search("mammography")
        self.assertEqual((result["status"], result["candidates"]), ("found", []))

    def test_doctor_selection_returns_the_catalog_codes(self):
        candidate = self.search("mammo")["candidates"][0]
        chosen = select_service(candidate["service_id"], self.catalog)
        self.assertEqual(chosen["match_type"], "doctor_selected")
        self.assertEqual([(c["authority"], c["code"]) for c in chosen["codes"]], [("MOH", "77056")])

    def test_selecting_an_unknown_service_is_refused(self):
        for service_id in ("svc_mri_shoulder", "", "MRI-0042"):
            with self.subTest(service_id):
                with self.assertRaises(LookupError):
                    select_service(service_id, self.catalog)
        with self.assertRaises(TypeError):
            select_service(None, self.catalog)

    def test_conflicting_partial_query_is_excluded_not_a_candidate(self):
        result = self.search("mammo biopsy")
        self.assertEqual(result["candidates"], [])


class SuggestionTests(SearchTestCase):
    """Suggestions while typing: part of a word or a typo gives candidates, never a code."""

    KNEE = ["svc_mri_knee", "svc_xray_knee"]

    def suggested(self, query: str) -> list[str]:
        result = self.search(query)
        self.assertEqual((result["status"], result["matches"]), ("candidates", []), f"{query!r} -> {result}")
        for candidate in result["candidates"]:
            self.assertNotIn("codes", candidate)
            self.assertIs(candidate["requires_doctor_selection"], True)
        return [c["service_id"] for c in result["candidates"]]

    def test_partial_word(self):
        for query in ("ركب", "ركبة", "الركبه", "برك", "knee", "kne", "nee"):
            with self.subTest(query):
                self.assertEqual(self.suggested(query), self.KNEE)
        self.assertEqual(self.suggested("mri"), ["svc_mri_brain", "svc_mri_knee"])

    def test_hebrew(self):
        for query in ("ברך", "בְּרֶךְ", "הברך"):
            with self.subTest(query):
                self.assertEqual(self.suggested(query), self.KNEE)
        self.assertEqual(self.suggested("קולונוס"), ["svc_colonoscopy_diag"])

    def test_typo(self):
        for query, service_id in (("colonscopy", "svc_colonoscopy_diag"), ("mamography", "svc_mammography_bilat"),
                                  ("ultrasond", "svc_us_abdomen"), ("קולונוסקופה", "svc_colonoscopy_diag")):
            with self.subTest(query):
                self.assertEqual(self.suggested(query)[0], service_id)
                self.assertEqual(self.search(query)["candidates"][0]["match_type"], "fuzzy")

    def test_a_typo_does_not_move_to_another_body_part(self):
        for query in ("hand MRI", "MRI shoulder", "MRI כתף", "MRI كتف", "CTA"):
            with self.subTest(query):
                self.assertNotFound(query)
        self.assertNotIn("svc_duplex_neck_arteries", self.suggested("الركبه"))   # الرقبة is the neck

    def test_code(self):
        result = self.search("73721")
        self.assertEqual(result["status"], "found")
        self.assertEqual([(m["service_id"], m["match_type"]) for m in result["matches"]], [("svc_mri_knee", "code")])
        self.assertEqual(result["matches"][0]["codes"][0]["code"], "73721")
        self.assertEqual(self.search("l5378")["matches"][0]["service_id"], "svc_colonoscopy_diag")
        self.assertNotFound("7372")    # a code is never completed or typo-matched
        self.assertNotFound("73722")

    def test_nothing_found(self):
        for query in ("zzzz", "blood test", "فحص دم", "בדיקת דם", "chest X-ray"):
            with self.subTest(query):
                self.assertNotFound(query)

    def test_ranking_and_limit(self):
        result = self.search("EEG")
        self.assertEqual([m["service_id"] for m in result["matches"]], ["svc_eeg"])
        self.assertEqual([(c["service_id"], c["match_type"]) for c in result["candidates"]],
                         [("svc_eeg_sleep", "prefix")])
        self.assertGreater(search_tool.SCORE_EXACT_PART, search_tool.SCORE_PARTIAL)
        self.assertGreater(search_tool.SCORE_PARTIAL, search_tool.SCORE_SUBSTRING)
        self.assertGreater(search_tool.SCORE_SUBSTRING, search_tool.SCORE_FUZZY)
        with mock.patch.object(search_tool, "MAX_RESULTS", 2):
            limited = self.search("تخطيط")
            self.assertEqual(len(limited["matches"]) + len(limited["candidates"]), 2)
        self.assertEqual(search_tool.MAX_RESULTS, 8)

    def test_negation_and_conflicts_still_need_review(self):
        for query in ("no knee", "לא ברך", "knee not needed"):
            with self.subTest(query):
                result = self.search(query)
                self.assertEqual((result["status"], result["matches"], result["candidates"]), ("needs_review", [], []))
                self.assertEqual({e["reason_code"] for e in result["excluded"]}, {"negated_statement"})
        self.assertNeedsReview("no CT", "svc_ct", "negated_statement")
        self.assertNeedsReview("mri contr", "svc_mri_knee", "contrast_requested")
        self.assertNotFound("mri with contr")   # "with" is never completed into "without contrast"

    def test_matched_part_is_marked_in_the_original_text(self):
        parts = self.search("ركب")["candidates"][0]["matched_parts"]
        self.assertEqual("".join(text for text, _ in parts), self.search("ركب")["candidates"][0]["matched_term"])
        self.assertEqual([text for text, hit in parts if hit], ["ركب"])
        self.assertEqual(search_tool._parts("בְּרֶךְ", [(0, "בר", 0)]), [["בְּרֶ", True], ["ךְ", False]])

    def test_plan_ignores_suggestion_only_words(self):
        for text in ("برك", "knee", "colonscopy", "73721"):
            with self.subTest(text):
                self.assertEqual(match_plan(approved_note([("doctor_statement", text)]), self.catalog)["matches"], [])


class MisspelledSafetyWordTests(SearchTestCase):
    """A misspelled conflict or negation word still goes to the doctor, without a code."""

    def assertBlocked(self, text: str, service_id: str, reason_code: str) -> None:
        for result in (self.search(text), match_plan(approved_note([("doctor_statement", text)]), self.catalog)):
            self.assertEqual(result["status"], "needs_review", f"{text!r} -> {result}")
            self.assertNotIn(service_id, [m["service_id"] for m in result["matches"]], text)
            self.assertIn((service_id, reason_code),
                          [(e["service_id"], e["reason_code"]) for e in result["excluded"]], text)
            for entry in result["excluded"]:
                self.assertNotIn("codes", entry)

    def test_contrast(self):
        for text in ("knee mri contrst", "knee MRI with contrsat", "MRI knee wiht contast",
                     "MRI ברך עם חומר ניגוד", "MRI ברך עם חומר ניגד", "רק MRI ברך עם ניגודד",
                     "رنين ركبة مع صبغة", "رنين ركبة مع صبعة", "رنين ركبة مع صغبة"):
            with self.subTest(text):
                self.assertBlocked(text, "svc_mri_knee", "contrast_requested")

    def test_a_misspelled_without_does_not_exempt(self):
        for text in ("knee MRI wihtout contrast", "knee MRI without contrst", "MRI ברך ללא חומר ניגד"):
            with self.subTest(text):
                self.assertBlocked(text, "svc_mri_knee", "contrast_requested")

    def test_negation(self):
        for text in ("nto CT", "nott CT", "CT not neded", "CT canceld", "לאא CT", "CT בוטלל",
                     "ما CT", "CT غير مطلب"):
            with self.subTest(text):
                self.assertBlocked(text, "svc_ct", "negated_statement")

    def test_ordinary_words_are_not_read_as_typos(self):
        for text in ("follow up on CT", "cancer follow up, CT", "cancer CT", "CT to be done", "done: CT", "נא לבצע CT"):
            with self.subTest(text):
                result = self.search(text)
                self.assertEqual(result["excluded"], [], result)
                self.assertEqual(match_plan(approved_note([("doctor_statement", text)]), self.catalog)["excluded"], [])

    def test_no_catalog_term_triggers_its_own_rules(self):
        for service in self.catalog.services:
            for term in service.terms:
                text = term.phrase.text
                with self.subTest(service=service.service_id, term=text):
                    self.assertIn(service.service_id, [m["service_id"] for m in self.search(text)["matches"]])


class PlanNegationContextTests(SearchTestCase):
    """Update decision 2: a negation counts only when it is attached to the service."""

    def plan_one(self, text: str) -> dict:
        return match_plan(approved_note([("doctor_statement", text)]), self.catalog)

    def test_negated_service_requests(self):
        cases = {"לא נדרש CT": "svc_ct", "CT לא נדרש": "svc_ct", "CT בוטל": "svc_ct", "no CT": "svc_ct",
                 "CT not needed": "svc_ct", "no need for colonoscopy": "svc_colonoscopy_diag",
                 "لا داعي لتخطيط قلب": "svc_ecg", "تخطيط قلب غير ضروري": "svc_ecg"}
        for text, service_id in cases.items():
            with self.subTest(text):
                result = self.plan_one(text)
                self.assertEqual(result["status"], "needs_review")
                self.assertEqual(result["matches"], [])
                self.assertEqual([(e["service_id"], e["reason_code"]) for e in result["excluded"]],
                                 [(service_id, "negated_statement")])

    def test_not_elsewhere_in_the_text_does_not_negate_the_service(self):
        for text in ("ECG, not urgent", "ECG not urgent", "not urgent: ECG", 'אק"ג, לא דחוף',
                     "تخطيط قلب، لا يوجد ألم", "brain MRI, no contrast", "MRI מוח ללא חומר ניגוד"):
            with self.subTest(text):
                result = self.plan_one(text)
                self.assertEqual(result["status"], "found", result)
                self.assertEqual(result["excluded"], [])

    def test_negation_applies_only_to_the_service_it_is_attached_to(self):
        for text in ("ECG, not CT", 'אק"ג ולא CT', "ECG today; no need for CT",
                     # these two need clause boundaries: the negation must not reach ECG
                     "No need for CT; ECG today", "ECG, CT not needed", 'אין צורך ב-CT. אק"ג היום'):
            with self.subTest(text):
                result = self.plan_one(text)
                self.assertEqual(result["status"], "needs_review")
                self.assertEqual([m["service_id"] for m in result["matches"]], ["svc_ecg"])
                self.assertEqual([(e["service_id"], e["reason_code"]) for e in result["excluded"]],
                                 [("svc_ct", "negated_statement")])


class PlanMultiServiceTests(SearchTestCase):
    """Update decision 4: every service in the plan is handled on its own."""

    def plan(self, *texts: str) -> dict:
        return match_plan(approved_note([("doctor_statement", t) for t in texts]), self.catalog)

    def test_matched_services_are_kept_next_to_a_conflicting_one(self):
        result = self.plan("ECG ואקו לב לילד")
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual([m["service_id"] for m in result["matches"]], ["svc_ecg"])
        self.assertEqual([(e["service_id"], e["reason_code"]) for e in result["excluded"]],
                         [("svc_echo_tte_adult", "pediatric_echo")])

    def test_review_items_are_visible_and_never_carry_codes(self):
        result = self.plan("ECG and echo, CT angiography", "brain MRI with contrast")
        self.assertEqual({m["service_id"] for m in result["matches"]}, {"svc_ecg", "svc_echo_tte_adult"})
        self.assertEqual({(e["service_id"], e["statement_id"]) for e in result["excluded"]},
                         {("svc_ct", 10), ("svc_mri_brain", 11)})
        for entry in result["excluded"]:
            self.assertNotIn("codes", entry)
        for match in result["matches"]:
            self.assertTrue(match["codes"])

    def test_same_service_in_two_statements_is_listed_once(self):
        result = self.plan("ECG", 'אק"ג חוזר בעוד שבוע')
        self.assertEqual([(m["service_id"], m["statement_ids"]) for m in result["matches"]],
                         [("svc_ecg", [10, 11])])



# --------------------------------------------------------------------------
# Referral agent (Phase 5)
# --------------------------------------------------------------------------
from services_guide.referral_agent import (InvalidNoteError, SelectionError, load_note,  # noqa: E402
                                           manual_search, select_manual, select_referral, suggest_referrals)


class ReferralAgentTestCase(SearchTestCase):
    def suggest(self, note: dict) -> dict:
        return suggest_referrals(note, self.catalog)

    def select(self, note: dict, statement_id, service_id) -> dict:
        return select_referral(note, statement_id, service_id, self.catalog)

    @staticmethod
    def doctor_plan(*texts: str) -> dict:
        return approved_note([("doctor_statement", t) for t in texts])

    @staticmethod
    def items(result: dict) -> dict:
        return {i["statement_id"]: i for i in result["items"]}


class ReferralInputTests(ReferralAgentTestCase):
    def test_valid_approved_json_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "approved_note.json"
            path.write_text(json.dumps(self.doctor_plan("קולונוסקופיה"), ensure_ascii=False), encoding="utf-8")
            result = self.suggest(load_note(path))
        self.assertEqual((result["output_type"], result["status"], result["encounter_id"]),
                         ("referral_suggestions", "found", "enc_test"))

    def test_unapproved_reports_are_rejected_and_give_no_suggestions(self):
        for status in ("draft", "rejected"):
            with self.subTest(status):
                with self.assertRaises(NoteNotApprovedError):
                    self.suggest(approved_note([("doctor_statement", "ECG")], status=status))
                with self.assertRaises(NoteNotApprovedError):
                    self.select(approved_note([("doctor_statement", "ECG")], status=status), 10, "svc_ecg")

    def test_missing_or_invalid_input_is_rejected(self):
        bad_notes = {
            "not a dict": ["ECG"],
            "missing sections": {k: v for k, v in self.doctor_plan("ECG").items() if k != "sections"},
            "approved without approval record": {k: v for k, v in self.doctor_plan("ECG").items() if k != "approval"},
            "statements not a list": dict(self.doctor_plan("ECG"), sections=[{"name": "plan", "statements": "ECG"}]),
            "unknown statement kind": dict(self.doctor_plan("ECG"), sections=[{"name": "plan", "statements": [
                {"id": 1, "text": "ECG", "kind": "order", "source_ids": [1]}]}]),
            "duplicate statement ids": dict(self.doctor_plan("ECG", "echo"), sections=[{"name": "plan", "statements": [
                {"id": 1, "text": "ECG", "kind": "doctor_statement", "source_ids": [1]},
                {"id": 1, "text": "echo", "kind": "doctor_statement", "source_ids": [1]}]}]),
        }
        for label, note in bad_notes.items():
            with self.subTest(label):
                with self.assertRaises(InvalidNoteError):
                    self.suggest(note)

    def test_missing_plan_section_gives_no_explicit_services(self):
        # Only the plan is read: a doctor statement in another section never becomes a referral.
        history = [{"name": "history", "statements": [
            {"id": 1, "text": "ECG last year", "kind": "doctor_statement", "source_ids": [1]}]}]
        note = approved_note([("doctor_statement", "x")], history)
        note["sections"] = history
        result = self.suggest(note)
        self.assertEqual((result["status"], result["items"]), ("no_explicit_services", []))

    def test_empty_plan(self):
        note = self.doctor_plan("ECG")
        note["sections"][-1]["statements"] = []
        with self.assertRaises(InvalidNoteError):  # note.schema.json: a section needs at least one statement
            self.suggest(note)
        only_ai = approved_note([("suggestion", "ECG"), ("patient_statement", "בקשה ל-CT")])
        self.assertEqual(self.suggest(only_ai)["status"], "no_explicit_services")
        self.assertEqual(self.suggest(only_ai)["items"], [])

    def test_invalid_json_files_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "broken.json").write_text("{not json", encoding="utf-8")
            (folder / "list.json").write_text("[]", encoding="utf-8")
            (folder / "latin1.json").write_bytes('{"t": "é"}'.encode("latin-1"))
            for name in ("broken.json", "list.json", "latin1.json", "missing.json"):
                with self.subTest(name):
                    with self.assertRaises(InvalidNoteError):
                        load_note(folder / name)

    def test_validation_errors_do_not_echo_note_text(self):
        note = self.doctor_plan("secret patient text")
        note["sections"][-1]["statements"][0]["kind"] = "order"
        with self.assertRaises(InvalidNoteError) as caught:
            self.suggest(note)
        self.assertNotIn("secret patient text", str(caught.exception) + " ".join(caught.exception.issues))


class ReferralSuggestionTests(ReferralAgentTestCase):
    def test_one_explicit_service(self):
        result = self.suggest(self.doctor_plan("קולונוסקופיה"))
        item = result["items"][0]
        self.assertEqual((item["statement_id"], item["status"]), (10, "found"))
        self.assertEqual([s["service_id"] for s in item["suggestions"]], ["svc_colonoscopy_diag"])

    def test_multiple_services_are_independent(self):
        items = self.items(self.suggest(self.doctor_plan('אק"ג', "קולונוסקופיה", "ממוגרפיה")))
        self.assertEqual({sid: [s["service_id"] for s in i["suggestions"]] for sid, i in items.items()},
                         {10: ["svc_ecg"], 11: ["svc_colonoscopy_diag"], 12: ["svc_mammography_bilat"]})

    def test_one_found_and_one_not_found(self):
        result = self.suggest(self.doctor_plan('אק"ג', "MRI של הכתף"))
        items = self.items(result)
        self.assertEqual((items[10]["status"], items[11]["status"]), ("found", "not_found"))
        self.assertEqual(items[11]["suggestions"], [])
        self.assertEqual(result["status"], "found")

    def test_needs_review_does_not_cancel_other_matches(self):
        result = self.suggest(self.doctor_plan('אק"ג ואקו לב לילד', "לא נדרש CT", "MRI כתף"))
        items = self.items(result)
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(items[10]["status"], "needs_review")
        self.assertEqual([s["service_id"] for s in items[10]["suggestions"]], ["svc_ecg"])
        self.assertEqual([(r["service_id"], r["reason_code"]) for r in items[10]["needs_review"]],
                         [("svc_echo_tte_adult", "pediatric_echo")])
        self.assertEqual([r["reason_code"] for r in items[11]["needs_review"]], ["negated_statement"])
        self.assertEqual(items[12]["status"], "not_found")
        for item in items.values():
            for entry in item["needs_review"]:
                self.assertNotIn("codes", entry)
                self.assertNotIn("suggested_codes", entry)

    def test_no_suggestions_from_symptoms_or_diagnosis(self):
        assessment = [{"name": "assessment", "statements": [
            {"id": 1, "text": "Suspected arrhythmia, needs ECG", "kind": "doctor_statement", "source_ids": [1]},
            {"id": 2, "text": "ECG", "kind": "suggestion", "source_ids": []}]}]
        note = approved_note([("doctor_statement", "chest pain and palpitations, follow up")], assessment)
        result = self.suggest(note)
        self.assertEqual(result["status"], "not_found")
        self.assertEqual([i["statement_id"] for i in result["items"]], [10])

    def test_suggestions_are_not_selections_or_finalized_referrals(self):
        result = self.suggest(self.doctor_plan("ECG"))
        suggestion = result["items"][0]["suggestions"][0]
        self.assertNotIn("codes", suggestion)            # codes appear only as suggested_codes
        self.assertTrue(suggestion["suggested_codes"])
        text = json.dumps(result)
        for marker in ("doctor_selection", "confirmed", "selection_status", "doctor_approved"):
            with self.subTest(marker):
                self.assertNotIn(marker, text)

    def test_moh_authority_and_unverified_status_are_preserved(self):
        codes = self.suggest(self.doctor_plan("ECG"))["items"][0]["suggestions"][0]["suggested_codes"]
        self.assertEqual(codes, [{"authority": "MOH", "code": "93000", "verification_status": "unverified",
                                  "source_name": seed_services.MOH_SOURCE_NAME, "source_url": None,
                                  "verified_on": None}])


class ReferralSelectionTests(ReferralAgentTestCase):
    def test_doctor_selects_a_suggested_service(self):
        note = self.doctor_plan("קולונוסקופיה")
        chosen = self.select(note, 10, "svc_colonoscopy_diag")
        self.assertEqual((chosen["output_type"], chosen["origin"], chosen["statement_id"], chosen["encounter_id"]),
                         ("doctor_selection", "plan", 10, "enc_test"))
        self.assertEqual(chosen["service"]["service_id"], "svc_colonoscopy_diag")
        self.assertEqual(set(chosen["service"]["name"]), {"ar", "he", "en"})
        self.assertEqual(chosen["codes"], [{"authority": "MOH", "code": "L5378", "verification_status": "unverified",
                                            "source_name": seed_services.MOH_SOURCE_NAME, "source_url": None,
                                            "verified_on": None}])

    def test_selection_is_never_approved_automatically(self):
        chosen = self.select(self.doctor_plan("ECG"), 10, "svc_ecg")
        self.assertIs(chosen["confirmed"], False)
        self.assertEqual(chosen["selection_status"], "selected_pending_confirmation")
        self.assertNotIn("doctor_approved", chosen)
        self.assertNotIn("decided_by", json.dumps(chosen))  # no invented doctor identity

    def test_selection_restricted_to_the_statement_suggestions(self):
        note = self.doctor_plan('אק"ג ואקו לב לילד', "קולונוסקופיה", "MRI כתף")
        refused = {
            "needs review": (10, "svc_echo_tte_adult"),
            "suggested for another statement": (10, "svc_colonoscopy_diag"),
            "never suggested": (11, "svc_ct"),
            "not_found statement": (12, "svc_mri_brain"),
            "unknown service": (10, "svc_mri_shoulder"),
            "unknown statement": (99, "svc_ecg"),
        }
        for label, (statement_id, service_id) in refused.items():
            with self.subTest(label):
                with self.assertRaises(SelectionError):
                    self.select(note, statement_id, service_id)

    def test_explicit_ids_are_required(self):
        note = self.doctor_plan("ECG")
        for statement_id, service_id in ((10, ""), (10, None), (True, "svc_ecg"), ("10", "svc_ecg"), (None, "svc_ecg")):
            with self.subTest(statement_id=statement_id, service_id=service_id):
                with self.assertRaises(SelectionError):
                    self.select(note, statement_id, service_id)

    def test_ai_suggestion_statements_cannot_be_selected(self):
        note = approved_note([("suggestion", "ECG"), ("doctor_statement", "קולונוסקופיה")])
        with self.assertRaises(SelectionError):
            self.select(note, 10, "svc_ecg")

    def test_statement_id_is_preserved_for_the_same_service_in_two_statements(self):
        note = self.doctor_plan("ECG", 'אק"ג חוזר בעוד שבוע')
        self.assertEqual([self.select(note, sid, "svc_ecg")["statement_id"] for sid in (10, 11)], [10, 11])

    def test_tampered_suggestions_cannot_change_the_selection(self):
        note = self.doctor_plan("ECG")
        suggestions = self.suggest(note)
        suggestions["items"][0]["suggestions"][0]["suggested_codes"][0].update(code="FAKE-1", authority="CLALIT")
        suggestions["items"][0]["suggestions"].append({"service_id": "svc_ct"})
        chosen = self.select(note, 10, "svc_ecg")
        self.assertEqual([(c["authority"], c["code"]) for c in chosen["codes"]], [("MOH", "93000")])
        with self.assertRaises(SelectionError):
            self.select(note, 10, "svc_ct")

    def test_modifying_a_selection_does_not_change_the_next_one(self):
        note = self.doctor_plan("ECG")
        first = self.select(note, 10, "svc_ecg")
        first["codes"][0]["code"] = "HACKED"
        first["service"]["name"]["en"] = "HACKED"
        again = self.select(note, 10, "svc_ecg")
        self.assertEqual((again["codes"][0]["code"], again["service"]["name"]["en"]),
                         ("93000", "ECG (Electrocardiogram), including interpretation and report"))

    def test_codes_come_only_from_the_database(self):
        uri = COMMITTED_DB.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            known = set(conn.execute("SELECT service_id, authority, code FROM service_codes").fetchall())
        note = self.doctor_plan('אק"ג', "קולונוסקופיה", "MRI מוח", "US בטן")
        for item in self.suggest(note)["items"]:
            for suggestion in item["suggestions"]:
                chosen = self.select(note, item["statement_id"], suggestion["service_id"])
                for code in chosen["codes"]:
                    self.assertIn((chosen["service"]["service_id"], code["authority"], code["code"]), known)

    def test_no_invented_clalit_or_hospital_codes(self):
        note = self.doctor_plan('אק"ג', "קולונוסקופיה", "MRI מוח", "ממוגרפיה", "EEG")
        outputs = [self.suggest(note)] + [self.select(note, i["statement_id"], s["service_id"])
                                          for i in self.suggest(note)["items"] for s in i["suggestions"]]
        authorities = {c["authority"] for o in outputs[1:] for c in o["codes"]}
        self.assertEqual(authorities, {"MOH"})
        for output in outputs:
            self.assertNotIn("clalit", json.dumps(output).lower())

    def test_dishonest_catalog_codes_are_refused(self):
        bad_codes = (
            {"authority": "CLALITX", "verification_status": "unverified", "verified_on": None},
            {"authority": "MOH", "verification_status": "verified", "source_url": None, "verified_on": None},
            {"authority": "MOH", "verification_status": "unverified", "verified_on": "2026-12-16"},
            {"authority": "MOH", "verification_status": "maybe", "verified_on": None},
        )
        ecg = next(s for s in self.catalog.services if s.service_id == "svc_ecg")
        for bad in bad_codes:
            with self.subTest(bad=bad):
                code = dict(ecg.codes[0], **bad)
                services = tuple(dataclasses.replace(s, codes=(code,)) if s is ecg else s
                                 for s in self.catalog.services)
                with self.assertRaises(SelectionError):
                    select_referral(self.doctor_plan("ECG"), 10, "svc_ecg", Catalog(services))


class ReferralManualSearchTests(ReferralAgentTestCase):
    def test_manual_search_in_three_languages(self):
        for query, service_id in (("تخطيط قلب", "svc_ecg"), ("קולונוסקופיה", "svc_colonoscopy_diag"),
                                  ("brain MRI", "svc_mri_brain")):
            with self.subTest(query):
                result = manual_search(query, self.catalog)
                self.assertEqual(result["status"], "found")
                self.assertEqual(result["matches"][0]["service_id"], service_id)

    def test_manual_selection_of_a_match_or_a_candidate(self):
        chosen = select_manual("mammo", "svc_mammography_bilat", self.catalog)
        self.assertEqual((chosen["origin"], chosen["statement_id"], chosen["confirmed"]), ("manual_search", None, False))
        self.assertEqual(chosen["codes"][0]["code"], "77056")
        self.assertEqual(select_manual("رنين دماغ", "svc_mri_brain", self.catalog)["codes"][0]["code"], "70551")

    def test_manual_selection_restricted_to_search_results(self):
        for query, service_id in (("ECG", "svc_ct"), ("brain MRI with contrast", "svc_mri_brain"),
                                  ("MRI knee", "svc_mri_brain"), ("ECG", "svc_mri_shoulder"), ("ECG", "")):
            with self.subTest(query=query, service_id=service_id):
                with self.assertRaises(SelectionError):
                    select_manual(query, service_id, self.catalog)

    def test_manual_and_plan_use_the_same_catalog_codes(self):
        plan_choice = self.select(self.doctor_plan("ECG"), 10, "svc_ecg")
        manual_choice = select_manual("ECG", "svc_ecg", self.catalog)
        self.assertEqual(plan_choice["codes"], manual_choice["codes"])


class ReferralDatabaseSafetyTests(unittest.TestCase):
    NOTE_TEXTS = ('אק"ג ואקו לב לילד', "קולונוסקופיה", "MRI כתף")

    def run_agent_flow(self, catalog=None) -> None:
        note = approved_note([("doctor_statement", t) for t in self.NOTE_TEXTS])
        suggest_referrals(note, catalog)
        select_referral(note, 10, "svc_ecg", catalog)
        manual_search("mammo", catalog)
        select_manual("mammo", "svc_mammography_bilat", catalog)

    def test_database_is_unchanged_by_the_agent(self):
        before = (hashlib.sha256(COMMITTED_DB.read_bytes()).hexdigest(), COMMITTED_DB.stat().st_mtime_ns)
        self.run_agent_flow(Catalog.load(COMMITTED_DB))
        after = (hashlib.sha256(COMMITTED_DB.read_bytes()).hexdigest(), COMMITTED_DB.stat().st_mtime_ns)
        self.assertEqual(before, after)
        self.assertEqual(sorted(p.name for p in COMMITTED_DB.parent.glob("services.db*")), ["services.db"])

    def test_default_catalog_connections_are_read_only_and_closed(self):
        real_connect = sqlite3.connect
        opened = []

        def spy(*args, **kwargs):
            conn = real_connect(*args, **kwargs)
            opened.append((args, kwargs, conn))
            return conn

        search_tool.default_catalog.cache_clear()
        self.addCleanup(search_tool.default_catalog.cache_clear)
        with mock.patch.object(search_tool.sqlite3, "connect", side_effect=spy):
            self.run_agent_flow()  # no catalog given: the agent loads the committed catalog itself
        self.assertEqual(len(opened), 1)  # loaded once, then searched in memory
        args, kwargs, conn = opened[0]
        self.assertTrue(args[0].endswith("?mode=ro") and kwargs.get("uri"))
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")  # closed

    def test_importing_the_agent_does_not_open_the_database(self):
        code = ("import sqlite3\n"
                "def refuse(*a, **k): raise AssertionError('database opened at import')\n"
                "sqlite3.connect = refuse\n"
                "import services_guide.referral_agent\n")
        done = subprocess.run([sys.executable, "-c", code], cwd=COMMITTED_DB.parent.parent,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_the_team_adapter_exists_and_the_agent_does_not_depend_on_it(self):
        # core/wiring.py loads services_guide/referral.py. It was created only once the referral
        # contract was agreed with P4; the independent agent must stay usable without it.
        self.assertTrue((COMMITTED_DB.parent / "referral.py").exists())
        self.assertNotIn("services_guide.referral\n", Path(referral_agent.__file__).read_text(encoding="utf-8"))
        self.assertNotIn("import referral\n", Path(referral_agent.__file__).read_text(encoding="utf-8"))



# --------------------------------------------------------------------------
# Phase 6: privacy of errors and agreed scope
# --------------------------------------------------------------------------
SECRET = "SYNTHETIC-PATIENT-Dana-Levi-ID-000000"  # synthetic marker, never real data


def exception_texts(exc: BaseException) -> str:
    """Everything an exception (and its whole chain) could reveal when logged or inspected."""
    parts, seen = [], set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        parts += [str(exc), repr(exc), repr(exc.args), repr(getattr(exc, "issues", ""))]
        for attr in ("doc", "object"):   # JSONDecodeError.doc / UnicodeDecodeError.object hold the input
            value = getattr(exc, attr, None)
            if value is not None:
                parts.append(value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value))
        exc = exc.__cause__ or exc.__context__
    return "\n".join(parts)


class ErrorPrivacyTests(ReferralAgentTestCase):
    def assertNoSecret(self, exc_type, fn, *args) -> None:
        with self.assertRaises(exc_type) as caught:
            fn(*args)
        self.assertNotIn(SECRET, exception_texts(caught.exception))

    def test_broken_json_file_does_not_leak_its_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "broken.json"
            broken.write_text('{"text": "' + SECRET + '", oops}', encoding="utf-8")
            bad_utf8 = Path(tmp) / "bad.json"
            bad_utf8.write_bytes(('{"text": "' + SECRET + '"} \xe9').encode("latin-1"))
            for path in (broken, bad_utf8):
                with self.subTest(path.name):
                    self.assertNoSecret(InvalidNoteError, load_note, path)

    def test_invalid_or_unapproved_notes_do_not_leak_text(self):
        invalid = self.doctor_plan(SECRET)
        invalid["sections"][-1]["statements"][0]["kind"] = "order"
        self.assertNoSecret(InvalidNoteError, self.suggest, invalid)
        draft = approved_note([("doctor_statement", SECRET)], status="draft")
        self.assertNoSecret(NoteNotApprovedError, self.suggest, draft)
        no_plan = self.doctor_plan("ECG")
        no_plan["sections"] = [{"name": "history", "statements": [
            {"id": 1, "text": SECRET, "kind": "doctor_statement", "source_ids": [1]}]}]
        self.assertNotIn(SECRET, json.dumps(self.suggest(no_plan), ensure_ascii=False))  # no error now; no text either

    def test_selection_errors_do_not_leak_text(self):
        note = self.doctor_plan(SECRET + " ECG")
        self.assertNoSecret(SelectionError, self.select, note, 10, "svc_ct")
        self.assertNoSecret(SelectionError, self.select, note, 99, "svc_ecg")
        self.assertNoSecret(SelectionError, select_manual, SECRET, "svc_ecg", self.catalog)
        self.assertNoSecret(ValueError, manual_search, SECRET * 100, self.catalog)

    def test_the_module_does_not_log_or_print(self):
        source = "\n".join(Path(m.__file__).read_text(encoding="utf-8")
                           for m in (referral_agent, search_tool))
        for forbidden in ("import logging", "print("):
            with self.subTest(forbidden):
                self.assertNotIn(forbidden, source)


class AgreedScopeTests(unittest.TestCase):
    """Final team decision: no recommendations or learning from doctor selections."""

    def test_catalog_has_only_the_three_agreed_tables(self):
        uri = COMMITTED_DB.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertEqual(tables, {"services", "service_keywords", "service_codes"})

    def test_results_carry_no_recommendation_or_popularity_fields(self):
        catalog = Catalog.load(COMMITTED_DB)
        note = approved_note([("doctor_statement", 'אק"ג וקולונוסקופיה')])
        outputs = (suggest_referrals(note, catalog), select_referral(note, 10, "svc_ecg", catalog),
                   manual_search("mammo", catalog), select_manual("ECG", "svc_ecg", catalog))
        text = json.dumps(outputs).lower()
        for word in ("recommend", "popular", "frequency", "selection_count"):
            with self.subTest(word):
                self.assertNotIn(word, text)



class NoStatementTextTests(ReferralAgentTestCase):
    """Agreed v1.1: outputs keep statement_id, never a copy of the note text."""

    def test_outputs_carry_statement_id_but_not_statement_text(self):
        note = self.doctor_plan(SECRET + ' אק"ג')
        suggestions = self.suggest(note)
        selection = self.select(note, 10, "svc_ecg")
        manual = select_manual("ECG", "svc_ecg", self.catalog)
        self.assertEqual(suggestions["items"][0]["statement_id"], 10)
        self.assertEqual(selection["statement_id"], 10)
        for output in (suggestions, selection, manual):
            text = json.dumps(output, ensure_ascii=False)
            self.assertNotIn("statement_text", text)
            self.assertNotIn(SECRET, text)



# --------------------------------------------------------------------------
# Guardrail checks for the three agreed checkpoints
# --------------------------------------------------------------------------
from services_guide.guardrails import check_before_confirmation, check_selection, check_suggestions  # noqa: E402


class GuardrailCheckTests(ReferralAgentTestCase):
    def setUp(self) -> None:
        self.note = self.doctor_plan('אק"ג ואקו לב לילד', "MRI כתף", "קולונוסקופיה")
        self.suggestions = self.suggest(self.note)
        self.selection = self.select(self.note, 10, "svc_ecg")

    # checkpoint 1 ---------------------------------------------------------
    def test_genuine_suggestions_pass(self):
        self.assertEqual(check_suggestions(self.note, self.suggestions), [])

    def test_tampered_suggestions_are_refused(self):
        cases = {
            "invented code": lambda s: s["items"][0]["suggestions"][0]["suggested_codes"][0].update(code="FAKE-1"),
            "MOH relabelled as Clalit": lambda s: s["items"][0]["suggestions"][0]["suggested_codes"][0].update(
                authority="CLALIT"),
            "code added to not_found": lambda s: s["items"][1]["suggestions"].append(
                dict(s["items"][0]["suggestions"][0])),
            "code added to needs_review": lambda s: s["items"][0]["needs_review"][0].update(codes=[{"code": "93307"}]),
            "unknown statement": lambda s: s["items"].append({"statement_id": 999, "status": "found",
                                                              "suggestions": [], "needs_review": []}),
            "other encounter": lambda s: s.update(encounter_id="enc_other"),
        }
        for label, mutate in cases.items():
            with self.subTest(label):
                tampered = json.loads(json.dumps(self.suggestions))
                mutate(tampered)
                reasons = check_suggestions(self.note, tampered)
                self.assertTrue(reasons)
                self.assertIn("suggestions_differ_from_catalog", reasons)

    def test_specific_reasons_are_reported(self):
        tampered = json.loads(json.dumps(self.suggestions))
        tampered["items"][1]["suggestions"].append(dict(tampered["items"][0]["suggestions"][0]))
        self.assertIn("code_in_not_found", check_suggestions(self.note, tampered))
        tampered = json.loads(json.dumps(self.suggestions))
        tampered["items"][0]["needs_review"][0]["codes"] = []
        self.assertIn("code_in_needs_review", check_suggestions(self.note, tampered))

    def test_suggestions_for_unapproved_or_invalid_notes_are_refused(self):
        draft = approved_note([("doctor_statement", "ECG")], status="draft")
        self.assertEqual(check_suggestions(draft, self.suggestions), ["note_not_approved"])
        self.assertEqual(check_suggestions({"x": 1}, self.suggestions), ["note_invalid"])
        self.assertEqual(check_suggestions(self.note, None), ["not_referral_suggestions"])

    # checkpoints 2 and 3 --------------------------------------------------
    def test_genuine_pending_selections_pass(self):
        manual = select_manual("mammo", "svc_mammography_bilat", self.catalog)
        for check in (check_selection, check_before_confirmation):
            with self.subTest(check.__name__):
                self.assertEqual(check(self.selection, self.note), [])
                self.assertEqual(check(manual, None), [])

    def test_needs_review_and_unsuggested_services_cannot_be_selected_or_confirmed(self):
        forged = json.loads(json.dumps(self.selection))
        forged["service"] = {"service_id": "svc_echo_tte_adult", "name": forged["service"]["name"],
                             "category": "imaging"}
        other = json.loads(json.dumps(self.selection))
        other.update(statement_id=11)  # not_found statement
        for check in (check_selection, check_before_confirmation):
            for label, sel in (("needs_review service", forged), ("not_found statement", other)):
                with self.subTest(check=check.__name__, case=label):
                    self.assertIn("selection_not_allowed", check(sel, self.note))

    def test_altered_or_confirmed_selections_are_refused(self):
        cases = {
            "invented code": (lambda s: s["codes"][0].update(code="FAKE-1"), "code_not_in_catalog"),
            "MOH relabelled as Clalit": (lambda s: s["codes"][0].update(authority="CLALIT"), "code_not_in_catalog"),
            "marked verified": (lambda s: s["codes"][0].update(verification_status="verified"), "code_not_in_catalog"),
            "self-confirmed": (lambda s: s.update(confirmed=True), "selection_not_pending"),
            "confirmation added": (lambda s: s.update(confirmation={"decided_by": "x", "decided_at": "y"}),
                                   "selection_not_pending"),
            "statement text added": (lambda s: s.update(statement_text="x"), "selection_differs_from_catalog"),
        }
        for label, (mutate, reason) in cases.items():
            with self.subTest(label):
                tampered = json.loads(json.dumps(self.selection))
                mutate(tampered)
                self.assertIn(reason, check_before_confirmation(tampered, self.note))

    def test_selection_checks_need_the_approved_note(self):
        self.assertEqual(check_selection(self.selection, None), ["note_required"])
        draft = approved_note([("doctor_statement", "ECG")], status="draft")
        self.assertEqual(check_selection(self.selection, draft), ["note_not_approved"])

    def test_manual_selection_rules(self):
        manual = select_manual("ECG", "svc_ecg", self.catalog)
        linked = dict(manual, statement_id=10)
        self.assertIn("manual_selection_linked_to_statement", check_selection(linked, None))
        unknown = dict(manual, service={"service_id": "svc_mri_shoulder", "name": manual["service"]["name"],
                                        "category": "imaging"})
        self.assertIn("unknown_service", check_selection(unknown, None))

    def test_checks_never_raise_and_never_echo_text(self):
        weird_inputs = (None, [], "text", 42, {"output_type": "doctor_selection", "origin": "plan",
                                                "service": "x", "statement_id": SECRET})
        for value in weird_inputs:
            with self.subTest(value=repr(value)[:30]):
                for reasons in (check_suggestions(self.note, value),
                                check_selection(value, self.note),
                                check_before_confirmation(value, self.doctor_plan(SECRET))):
                    self.assertTrue(reasons)
                    self.assertTrue(all(isinstance(r, str) and r.isidentifier() for r in reasons))
                    self.assertNotIn(SECRET, " ".join(reasons))



# --------------------------------------------------------------------------
# End-to-end scenarios (services_guide/scenarios/*.json)
# --------------------------------------------------------------------------
from services_guide import run_scenarios  # noqa: E402


class ScenarioTests(SearchTestCase):
    def test_all_scenarios_pass(self):
        scenarios = [local_scenario(s) for s in run_scenarios.load_scenarios()]
        self.assertGreaterEqual(len(scenarios), 8)
        for scenario in scenarios:
            with self.subTest(scenario["id"]):
                checks = run_scenarios.run_scenario(scenario, self.catalog)
                self.assertTrue(checks)
                self.assertEqual([c for c in checks if not c.ok], [])

    def test_scenario_notes_follow_the_shared_note_schema(self):
        from core.validate_schemas import validate
        for scenario in map(local_scenario, run_scenarios.load_scenarios()):
            if scenario.get("note") is not None:
                with self.subTest(scenario["id"]):
                    self.assertEqual(validate("note", scenario["note"]), [])

    def test_the_runner_reports_wrong_expectations(self):
        scenario = local_scenario(run_scenarios.load_scenarios()[0])
        scenario["doctor_selections"][0]["expect_codes"] = [["CLALIT", "L5378"]]
        scenario["expected"]["items"][0]["status"] = "not_found"
        failed = [c.step for c in run_scenarios.run_scenario(scenario, self.catalog) if not c.ok]
        self.assertEqual(len(failed), 2)



# --------------------------------------------------------------------------
# Security hardening (J1-J5): regressions and documented limitations
# --------------------------------------------------------------------------
import inspect  # noqa: E402
import operator  # noqa: E402
from types import MappingProxyType  # noqa: E402

from services_guide import guardrails  # noqa: E402


class SecurityTestCase(ReferralAgentTestCase):
    def setUp(self) -> None:
        # 10: ECG + adult echo suggested; 11: ECG again; 12: child echo (needs_review)
        self.note = self.doctor_plan('אק"ג ואקו לב', 'אק"ג חוזר', "אקו לב לילד")
        self.selection = self.select(self.note, 10, "svc_ecg")
        self.suggestions = self.suggest(self.note)

    @staticmethod
    def changed(obj: dict, mutate) -> dict:
        copy_ = json.loads(json.dumps(obj))
        mutate(copy_)
        return copy_


class SecurityRegressionTests(SecurityTestCase):
    """Alterations that make an output inconsistent with the note and catalog are detected."""

    def test_invalid_codes_and_authorities(self):
        cases = {
            "unknown code": lambda s: s["codes"][0].update(code="99999"),
            "MOH relabelled CLALIT": lambda s: s["codes"][0].update(authority="CLALIT"),
            "MOH relabelled HOSPITAL": lambda s: s["codes"][0].update(authority="HOSPITAL", issuer="X"),
            "lower-case authority": lambda s: s["codes"][0].update(authority="moh"),
            "marked verified": lambda s: s["codes"][0].update(verification_status="verified"),
            "invented source URL": lambda s: s["codes"][0].update(source_url="https://example.org"),
            "extra invented code": lambda s: s["codes"].append(dict(s["codes"][0], authority="CLALIT")),
            "codes removed": lambda s: s.update(codes=[]),
        }
        for label, mutate in cases.items():
            with self.subTest(label):
                reasons = check_before_confirmation(self.changed(self.selection, mutate), self.note)
                self.assertIn("code_not_in_catalog", reasons)
        tampered = self.changed(self.suggestions,
                                lambda s: s["items"][0]["suggestions"][0]["suggested_codes"][0].update(authority="CLALIT"))
        self.assertIn("code_not_in_catalog", check_suggestions(self.note, tampered))

    def test_invalid_service_ids(self):
        for service_id in ("svc_mri_shoulder", "", None, 42, "svc_echo_tte_adult_x"):
            with self.subTest(service_id=service_id):
                forged = self.changed(self.selection, lambda s: s["service"].update(service_id=service_id))
                self.assertTrue(check_selection(forged, self.note))
        child_echo = self.changed(self.selection, lambda s: s.update(statement_id=12))
        child_echo["service"]["service_id"] = "svc_echo_tte_adult"
        self.assertIn("selection_not_allowed", check_selection(child_echo, self.note))

    def test_invalid_selection_states(self):
        cases = {
            "confirmed True": lambda s: s.update(confirmed=True),
            "confirmed 0": lambda s: s.update(confirmed=0),
            "confirmed 'false'": lambda s: s.update(confirmed="false"),
            "confirmed missing": lambda s: s.pop("confirmed"),
            "status confirmed": lambda s: s.update(selection_status="confirmed"),
            "status missing": lambda s: s.pop("selection_status"),
            "confirmation added": lambda s: s.update(confirmation={"decided_by": "x", "decided_at": "y"}),
        }
        for label, mutate in cases.items():
            with self.subTest(label):
                self.assertIn("selection_not_pending",
                              check_before_confirmation(self.changed(self.selection, mutate), self.note))

    def test_invalid_statement_ids_in_selections(self):
        for value in (True, False, 10.0, "10", None, -1, [10]):
            with self.subTest(value=value):
                forged = dict(self.selection, statement_id=value)
                self.assertIn("invalid_statement_id", check_selection(forged, self.note))
                with self.assertRaises(SelectionError):
                    self.select(self.note, value, "svc_ecg")
        self.assertIn("selection_not_allowed", check_selection(dict(self.selection, statement_id=99), self.note))

    def test_invalid_statement_ids_in_suggestions(self):
        for value in (11.0, True, "11", None, -1):
            with self.subTest(value=value):
                forged = self.changed(self.suggestions, lambda s: s["items"][1].update(statement_id=value))
                self.assertIn("invalid_statement_id", check_suggestions(self.note, forged))

    def test_notes_with_non_integer_statement_ids_are_refused(self):
        from core.validate_schemas import validate
        note = self.doctor_plan("ECG")
        note["sections"][-1]["statements"][0]["id"] = 10.0
        self.assertEqual(validate("note", note), [])  # the shared validator accepts 10.0 ...
        with self.assertRaises(InvalidNoteError):      # ... the Services Guide does not
            self.suggest(note)
        self.assertEqual(check_suggestions(note, self.suggestions), ["note_invalid"])

    def test_type_changes_are_not_hidden_by_python_equality(self):
        # 1.0 == 1 == True in Python; the checks compare canonical JSON instead.
        note = self.doctor_plan("ECG")
        suggestions = self.suggest(note)
        self.assertEqual(suggestions["items"][0]["suggestions"][0]["score"], 1.0)
        for value in (1, True):
            with self.subTest(score=value):
                forged = self.changed(suggestions, lambda s: s["items"][0]["suggestions"][0].update(score=value))
                self.assertEqual(forged, suggestions)  # Python's == cannot tell them apart
                self.assertEqual(check_suggestions(note, forged), ["suggestions_differ_from_catalog"])

    def test_public_guardrails_do_not_accept_a_catalog(self):
        for fn in (check_suggestions, check_selection, check_before_confirmation):
            with self.subTest(fn.__name__):
                self.assertNotIn("catalog", inspect.signature(fn).parameters)
                with self.assertRaises(TypeError):
                    fn({}, {}, catalog=self.catalog)

    def test_selection_built_with_a_forged_catalog_is_detected_by_the_trusted_one(self):
        ecg = next(s for s in self.catalog.services if s.service_id == "svc_ecg")
        forged_catalog = Catalog(tuple(
            dataclasses.replace(s, codes=(dict(ecg.codes[0], code="FAKE1"),)) if s is ecg else s
            for s in self.catalog.services))
        forged = select_referral(self.note, 10, "svc_ecg", forged_catalog)
        self.assertIn("code_not_in_catalog", check_before_confirmation(forged, self.note))


class CatalogImmutabilityTests(SearchTestCase):
    def test_nested_catalog_structures_cannot_be_mutated(self):
        service = self.catalog.services[0]
        attempts = {
            "code value": lambda: operator.setitem(service.codes[0], "code", "X"),
            "code key added": lambda: operator.setitem(service.codes[0], "issuer", "X"),
            "code key deleted": lambda: operator.delitem(service.codes[0], "code"),
            "name value": lambda: operator.setitem(service.name, "en", "X"),
            "codes tuple": lambda: operator.setitem(service.codes, 0, {}),
            "services tuple": lambda: operator.setitem(self.catalog.services, 0, service),
        }
        for label, attempt in attempts.items():
            with self.subTest(label):
                with self.assertRaises(TypeError):
                    attempt()
        for attr in ("service_id", "name", "codes", "terms"):
            with self.subTest(attr=attr):
                with self.assertRaises(dataclasses.FrozenInstanceError):
                    setattr(service, attr, None)
        self.assertIsInstance(service.name, MappingProxyType)
        self.assertTrue(all(isinstance(c, MappingProxyType) for c in service.codes))

    def test_default_catalog_cannot_be_mutated_in_process(self):
        cached = search_tool.default_catalog()
        ecg = next(s for s in cached.services if s.service_id == "svc_ecg")
        with self.assertRaises(TypeError):
            ecg.codes[0]["code"] = "MUTATED"
        self.assertEqual(select_service("svc_ecg")["codes"][0]["code"], "93000")

    def test_construction_copies_the_callers_dicts(self):
        name = {"ar": "أ", "he": "א", "en": "a"}
        code = {"authority": "MOH", "code": "1", "verification_status": "unverified",
                "source_name": "s", "source_url": None, "verified_on": None}
        service = search_tool.CatalogService("svc_x", name, "lab", (code,), ())
        name["en"], code["code"] = "changed", "changed"
        self.assertEqual((service.name["en"], service.codes[0]["code"]), ("a", "1"))

    def test_public_copies_are_independent_plain_dicts(self):
        service = self.catalog.services[0]
        copy_ = service.public()
        self.assertIs(type(copy_["name"]), dict)
        self.assertIs(type(copy_["codes"][0]), dict)
        copy_["codes"][0]["code"] = "X"
        copy_["name"]["en"] = "X"
        self.assertNotEqual(service.codes[0]["code"], "X")
        self.assertNotEqual(service.name["en"], "X")
        json.dumps(copy_)


class SecurityLimitationTests(SecurityTestCase):
    """KNOWN LIMITATIONS: outside the module's guarantee.

    The checks verify consistency with the supplied note and the trusted
    catalog. They do not prove that an object is the one the doctor chose,
    that the note is the approved one, or that nothing changed after the
    check. These tests document that the forgeries below are NOT detected,
    so nobody claims otherwise; the orchestrator mitigations (D1-D5 in
    INTEGRATION_PROPOSAL.md) are what protects against them.
    """

    def test_limitation_a_valid_alternative_service_passes(self):
        # Mitigation D2: the orchestrator builds the selection from the doctor's action.
        echo = self.select(self.note, 10, "svc_echo_tte_adult")
        self.assertEqual(check_before_confirmation(echo, self.note), [])

    def test_limitation_same_service_under_another_valid_statement_passes(self):
        moved = dict(self.selection, statement_id=11)
        self.assertEqual(check_before_confirmation(moved, self.note), [])

    def test_limitation_manual_selection_is_checked_against_the_catalog_only(self):
        # Any catalog service passes as a manual selection, even one that is under
        # needs_review in the plan (child echo). Mitigation D5: record it as the doctor's action.
        for service_id in ("svc_ct", "svc_echo_tte_adult"):
            with self.subTest(service_id):
                manual = referral_agent._selection("manual_search", service_id, self.catalog,
                                                   encounter_id=None, statement_id=None)
                self.assertEqual(check_before_confirmation(manual, None), [])

    def test_limitation_an_edited_note_with_a_matching_selection_passes(self):
        # Mitigation D1: pass the orchestrator's own stored, fingerprinted approved note.
        edited = json.loads(json.dumps(self.note))
        edited["sections"][-1]["statements"][2]["text"] = "אקו לב"          # "child" removed
        forged = self.select(edited, 12, "svc_echo_tte_adult")
        self.assertEqual(check_before_confirmation(forged, edited), [])      # not detected
        self.assertIn("selection_not_allowed", check_before_confirmation(forged, self.note))  # detected

    def test_limitation_test_only_catalog_injection_trusts_the_given_catalog(self):
        # Why public checks no longer take a catalog: with a forged one, forged codes pass.
        ecg = next(s for s in self.catalog.services if s.service_id == "svc_ecg")
        forged_catalog = Catalog(tuple(
            dataclasses.replace(s, codes=(dict(ecg.codes[0], code="FAKE1"),)) if s is ecg else s
            for s in self.catalog.services))
        forged = select_referral(self.note, 10, "svc_ecg", forged_catalog)
        self.assertEqual(guardrails._check_selection(forged, self.note, forged_catalog), [])

    def test_limitation_changes_after_validation_are_not_seen(self):
        # Mitigation D3/D4: fingerprint the pending selection; use a deep copy made after the check.
        selection = json.loads(json.dumps(self.selection))
        self.assertEqual(check_before_confirmation(selection, self.note), [])
        selection["codes"][0]["code"] = "CHANGED-AFTER-CHECK"
        self.assertEqual(selection["codes"][0]["code"], "CHANGED-AFTER-CHECK")  # the earlier [] cannot reflect this
        self.assertIn("code_not_in_catalog", check_before_confirmation(selection, self.note))  # only a new check sees it



# --------------------------------------------------------------------------
# Notes with nothing to refer: no plan section, or no plan doctor statement
# --------------------------------------------------------------------------
class NoExplicitServicesTests(ReferralAgentTestCase):
    """P2 omits empty sections, so an approved note may have no plan at all."""

    @staticmethod
    def without_plan() -> dict:
        note = approved_note([("doctor_statement", "ECG")], [{"name": "chief_complaint", "statements": [
            {"id": 1, "text": "Patient reports knee pain for two weeks", "kind": "patient_statement",
             "source_ids": [1]}]}])
        note["sections"] = [s for s in note["sections"] if s["name"] != "plan"]
        return note

    @staticmethod
    def plan_without_doctor_statement() -> dict:
        return approved_note([("suggestion", "ECG"), ("patient_statement", "בקשה ל-CT")])

    def cases(self) -> dict:
        return {"no plan section": self.without_plan(),
                "no plan doctor_statement": self.plan_without_doctor_statement()}

    def test_gives_no_explicit_services_instead_of_an_error(self):
        for label, note in self.cases().items():
            with self.subTest(label):
                from core.validate_schemas import validate
                self.assertEqual(validate("note", note), [])
                result = self.suggest(note)
                self.assertEqual(result["status"], "no_explicit_services")
                self.assertEqual(result["items"], [])
                self.assertEqual(result["encounter_id"], note["encounter_id"])

    def test_guardrails_accept_the_output_and_refuse_selections(self):
        for label, note in self.cases().items():
            with self.subTest(label):
                result = self.suggest(note)
                self.assertEqual(check_suggestions(note, result), [])
                forged = json.loads(json.dumps(result))
                forged["status"] = "found"
                self.assertEqual(check_suggestions(note, forged), ["suggestions_differ_from_catalog"])
                with self.assertRaises(SelectionError):
                    self.select(note, 10, "svc_ecg")
                selection = self.select(self.doctor_plan("ECG"), 10, "svc_ecg")
                self.assertEqual(check_selection(selection, note), ["selection_not_allowed"])

    def test_unapproved_or_invalid_notes_are_still_refused(self):
        draft = self.without_plan()
        draft["status"] = "draft"
        draft.pop("approval")
        with self.assertRaises(NoteNotApprovedError):
            self.suggest(draft)
        invalid = self.without_plan()
        invalid["sections"] = []
        with self.assertRaises(InvalidNoteError):
            self.suggest(invalid)



# --------------------------------------------------------------------------
# Knee MRI and knee X-ray (added so the P2 demo plan resolves)
# --------------------------------------------------------------------------
class KneeServicesTests(ReferralAgentTestCase):
    def assertFound(self, query: str, service_id: str, code: str) -> None:
        result = search_services(query, self.catalog)
        self.assertEqual(result["status"], "found", query)
        self.assertEqual([(m["service_id"], [(c["authority"], c["code"], c["verification_status"])
                                             for c in m["codes"]]) for m in result["matches"]],
                         [(service_id, [("MOH", code, "unverified")])], query)

    def test_requested_keywords_find_the_right_service(self):
        for query in ("رنين ركبة", "MRI של הברך", "knee MRI", "MRI of the knee", "رنين مغناطيسي للركبة"):
            with self.subTest(query):
                self.assertFound(query, "svc_mri_knee", "73721")
        for query in ("صورة ركبة", "צילום ברך", "knee X-ray", "X-ray of the knee", "صورة أشعة للركبة"):
            with self.subTest(query):
                self.assertFound(query, "svc_xray_knee", "73560")

    def test_the_names_are_the_official_moh_names(self):
        # 73721 is not knee-specific: the display must not claim a knee-only code.
        names = {s.service_id: dict(s.name) for s in self.catalog.services}
        self.assertEqual(names["svc_mri_knee"]["en"], "Lower extremity joints MRI, without contrast material")
        self.assertEqual(names["svc_mri_knee"]["he"], "MRI מפרקי הגף התחתון")
        self.assertEqual(names["svc_xray_knee"]["en"], "Knee radiologic examination, up to two views, per side")
        self.assertEqual(names["svc_xray_knee"]["he"], "צילום ברך, עד שני מבטים, לצד")

    def test_variants_with_other_codes_go_to_review_without_codes(self):
        cases = {
            "knee MRI with contrast": ("svc_mri_knee", "contrast_requested"),
            "MRI ברך עם חומר ניגוד": ("svc_mri_knee", "contrast_requested"),
            "رنين ركبة مع صبغة": ("svc_mri_knee", "contrast_requested"),
            "knee MRI, MRA": ("svc_mri_knee", "mri_variant"),
            "knee X-ray, three views": ("svc_xray_knee", "xray_variant"),
            "צילום ברך, מבט שלישי": ("svc_xray_knee", "xray_variant"),
            "knee X-ray and arthrography": ("svc_xray_knee", "xray_variant"),
            "صورة ركبة ورنين": ("svc_xray_knee", "other_modality"),
        }
        for query, (service_id, reason) in cases.items():
            with self.subTest(query):
                result = search_services(query, self.catalog)
                self.assertEqual(result["status"], "needs_review")
                self.assertIn((service_id, reason), [(e["service_id"], e["reason_code"]) for e in result["excluded"]])
                self.assertNotIn(service_id, [m["service_id"] for m in result["matches"]])
                for entry in result["excluded"]:
                    self.assertNotIn("codes", entry)
        self.assertFound("knee MRI without contrast", "svc_mri_knee", "73721")

    def test_other_joints_are_still_not_found(self):
        for query in ("MRI shoulder", "MRI כתף", "MRI كتف", "hip X-ray"):
            with self.subTest(query):
                self.assertEqual(search_services(query, self.catalog)["status"], "not_found")

    def test_p2_draft_note_output_resolves(self):
        try:
            from documentation_agent.draft_note import draft_note
            from tests.test_documentation_rules import make_transcript
        except ImportError:
            self.skipTest("documentation_agent (P2) is not on this branch")
        orders = {"بطلب تصوير رنين مغناطيسي للركبة.": ("svc_mri_knee", "73721"),
                  "رح أطلب صورة أشعة للركبة": ("svc_xray_knee", "73560")}
        for order, (service_id, code) in orders.items():
            for language in ("en", "he"):
                with self.subTest(order=service_id, language=language), \
                        mock.patch.dict("os.environ", {"RAFIQ_NOTE_LANGUAGE": language}):
                    note = draft_note(make_transcript(("عندي وجع بالركبة من أسبوعين", "patient", "ar"),
                                                      (order, "doctor", "ar")))
                    note = dict(note, status="approved",
                                approval={"decided_by": "dr_test", "decided_at": "2026-12-18T10:00:00Z"})
                    result = self.suggest(note)
                    self.assertEqual(result["status"], "found")
                    [item] = result["items"]
                    self.assertEqual([(s["service_id"], s["suggested_codes"][0]["code"]) for s in item["suggestions"]],
                                     [(service_id, code)])
                    self.assertEqual(check_suggestions(note, result), [])
                    selection = self.select(note, item["statement_id"], service_id)
                    self.assertEqual(check_before_confirmation(selection, note), [])



# --------------------------------------------------------------------------
# referral.schema.json v1.2 (owned by Person 3)
# --------------------------------------------------------------------------
class ReferralSchemaV12Tests(unittest.TestCase):
    """v1.2 only loosens rules and adds optional fields, so a v1.1 document stays valid."""

    @staticmethod
    def doc(handoff_type: int = 1) -> dict:
        from tests.fixtures import valid_referral
        return valid_referral(handoff_type)

    @staticmethod
    def issues(doc: dict) -> list:
        from core.validate_schemas import validate
        return validate("referral", doc)

    def test_the_team_fixture_is_valid_v12(self):
        doc = self.doc()
        self.assertEqual(doc["schema_version"], "1.2")
        self.assertEqual(self.issues(doc), [])

    def test_the_old_version_is_still_accepted(self):
        self.assertEqual(self.issues(dict(self.doc(), schema_version="1.1")), [])
        self.assertTrue(self.issues(dict(self.doc(), schema_version="1.0")))

    def test_exempt_may_be_unknown(self):
        for value in (True, False, None):
            with self.subTest(value=value):
                doc = self.doc()
                doc["copay"] = {"amount": None, "currency": "ILS", "exempt": value}
                self.assertEqual(self.issues(doc), [])
        for value in ("yes", 0, 1, []):
            with self.subTest(refused=value):
                doc = self.doc()
                doc["copay"]["exempt"] = value
                self.assertTrue(self.issues(doc))

    def test_a_location_may_have_no_languages(self):
        doc = self.doc()
        doc["service"]["locations"] = [{"name": "عند السكرتيرة", "languages": []}]
        self.assertEqual(self.issues(doc), [])
        for bad in ([{"name": "x", "languages": ["ar", "ar"]}], [{"name": "x", "languages": ["fr"]}],
                    [{"name": " ", "languages": []}], []):
            with self.subTest(bad=bad):
                doc = self.doc()
                doc["service"]["locations"] = bad
                self.assertTrue(self.issues(doc))

    def test_next_step_is_optional_and_restricted(self):
        self.assertNotIn("next_step", self.doc())
        for value in ("secretary", "referral_ready"):
            with self.subTest(value=value):
                self.assertEqual(self.issues(dict(self.doc(), next_step=value)), [])
        for value in ("", "done", None, 1, True):
            with self.subTest(refused=value):
                self.assertTrue(self.issues(dict(self.doc(), next_step=value)))

    def test_code_verification_status_is_optional_and_restricted(self):
        for value in ("verified", "unverified", "illustrative"):
            with self.subTest(value=value):
                doc = self.doc()
                doc["service"]["codes"][0]["verification_status"] = value
                self.assertEqual(self.issues(doc), [])
        for value in ("maybe", "UNVERIFIED", None, True):
            with self.subTest(refused=value):
                doc = self.doc()
                doc["service"]["codes"][0]["verification_status"] = value
                self.assertTrue(self.issues(doc))

    def test_unchanged_rules_still_hold(self):
        def broken(mutate, handoff_type=1):
            doc = self.doc(handoff_type)
            mutate(doc)
            return doc
        cases = {
            "unknown field": broken(lambda d: d.update(extra=1)),
            "unknown field in a code": broken(lambda d: d["service"]["codes"][0].update(source_url="https://x.org")),
            "no codes": broken(lambda d: d["service"].update(codes=[])),
            "negative amount": broken(lambda d: d["copay"].update(amount=-1)),
            "needs_form17 not boolean": broken(lambda d: d.update(needs_form17=None)),
            "handoff 3 without required_actions": broken(lambda d: d.pop("required_actions"), 3),
            "handoff 2 without booking_contact": broken(lambda d: d.pop("booking_contact"), 2),
            "empty what_to_bring": broken(lambda d: d["patient_card"].update(what_to_bring=[])),
            "missing patient card": broken(lambda d: d.pop("patient_card")),
            "uppercase authority": broken(lambda d: d["service"]["codes"][0].update(authority="MOH")),
        }
        for label, doc in cases.items():
            with self.subTest(label):
                self.assertTrue(self.issues(doc))
        doc = self.doc()
        doc["service"]["codes"].append(dict(doc["service"]["codes"][0]))
        self.assertEqual([i.message for i in self.issues(doc)], ["duplicate authority"])



# --------------------------------------------------------------------------
# services_guide/referral.py: build_referral (team entry point, schema v1.2)
# --------------------------------------------------------------------------
import copy  # noqa: E402
import re  # noqa: E402

from core.validate_schemas import ValidationIssue, validate as validate_document  # noqa: E402
from services_guide import referral as referral_module  # noqa: E402
from services_guide.referral import (ReferralBuildError, ReferralInputError, ReferralRefusal,  # noqa: E402
                                     ServiceNotResolved, build_referral)

SECRETARY = "عند السكرتيرة"


class BuildReferralTests(ReferralAgentTestCase):
    def p2_note(self, language: str, order: str = "بطلب تصوير رنين مغناطيسي للركبة.") -> tuple[dict, dict]:
        try:
            from documentation_agent.draft_note import draft_note
            from tests.test_documentation_rules import make_transcript
        except ImportError:
            self.skipTest("documentation_agent (P2) is not on this branch")
        transcript = make_transcript(("عندي وجع بالركبة من أسبوعين", "patient", "ar"), (order, "doctor", "ar"))
        with mock.patch.dict("os.environ", {"RAFIQ_NOTE_LANGUAGE": language}):
            note = draft_note(transcript)
        return dict(note, status="approved",
                    approval={"decided_by": "dr_test", "decided_at": "2026-12-18T10:00:00Z"}), transcript

    def refusal(self, note: dict, **kwargs) -> ReferralRefusal:
        with self.assertRaises(ReferralRefusal) as caught:
            build_referral(note, None, **kwargs)
        return caught.exception

    # -- the real P2 output -------------------------------------------------
    def test_real_p2_note_builds_a_valid_v12_referral(self):
        catalog_code = next(c for c in select_service("svc_mri_knee")["codes"])
        for language in ("en", "he"):
            for form17 in (False, True):
                with self.subTest(language=language, needs_form17=form17):
                    note, transcript = self.p2_note(language)
                    doc = build_referral(note, transcript, needs_form17=form17)
                    self.assertEqual(validate_document("referral", doc), [])
                    self.assertEqual((doc["schema_version"], doc["encounter_id"], doc["doctor_approved"]),
                                     ("1.2", note["encounter_id"], False))
                    self.assertEqual(doc["service"]["service_id"], "svc_mri_knee")
                    self.assertEqual(doc["service"]["codes"], [{"authority": "moh", "code": catalog_code["code"],
                                                                "verification_status": "unverified"}])
                    self.assertEqual(doc["service"]["locations"], [{"name": SECRETARY, "languages": []}])
                    self.assertEqual(doc["copay"], {"amount": None, "currency": "ILS", "exempt": None})
                    self.assertEqual((doc["support"], doc["needs_form17"]), ([], form17))
                    card = doc["patient_card"]
                    self.assertEqual([card[k] for k in ("where_to_book", "how_much", "coverage_confirmed_by",
                                                        "appointment_confirmed_by")], [SECRETARY] * 4)
                    self.assertEqual(card["what_to_bring"], ["التحويلة"])
                    if form17:
                        self.assertEqual((doc["handoff_type"], doc["next_step"]), (3, "secretary"))
                        self.assertEqual(doc["required_actions"], ["توجّه إلى السكرتيرة لإصدار טופס 17"])
                    else:
                        self.assertEqual((doc["handoff_type"], doc["next_step"]), (1, "referral_ready"))
                        self.assertNotIn("required_actions", doc)

    def test_the_p2_xray_order_resolves_to_the_xray_service(self):
        note, _ = self.p2_note("en", "رح أطلب صورة أشعة للركبة")
        doc = build_referral(note, None, needs_form17=False)
        self.assertEqual((doc["service"]["service_id"], doc["service"]["codes"][0]["code"]), ("svc_xray_knee", "73560"))

    # -- the doctor's Form 17 answer ----------------------------------------
    def test_the_form17_answer_is_required_and_never_defaulted(self):
        note = self.doctor_plan("MRI של הברך")
        for value in (None, 0, 1, "yes", "true", [], {}):
            with self.subTest(value=value):
                self.assertEqual(self.refusal(note, needs_form17=value).reason, "form17_answer_required")
        self.assertEqual(self.refusal(note).reason, "form17_answer_required")

    # -- no service can be chosen -------------------------------------------
    def test_unresolved_services_raise_with_static_reasons(self):
        cases = {
            "not found": (self.doctor_plan("MRI של הכתף"), "not_found"),
            "negated": (self.doctor_plan("לא נדרש MRI של הברך"), "needs_review"),
            "conflicting detail": (self.doctor_plan("knee MRI with contrast"), "needs_review"),
            "two services": (self.doctor_plan("MRI של הברך", 'אק"ג'), "multiple"),
            "no plan doctor statement": (approved_note([("patient_statement", "MRI של הברך")]), "no_explicit_services"),
        }
        for label, (note, code) in cases.items():
            with self.subTest(label):
                error = self.refusal(note, needs_form17=False)
                self.assertIsInstance(error, ServiceNotResolved)
                self.assertEqual((error.code, error.reason, str(error)), (code, "service_" + code, "service_" + code))

    def test_a_note_without_a_plan_is_no_explicit_services(self):
        note = NoExplicitServicesTests.without_plan()
        self.assertEqual(self.refusal(note, needs_form17=False).reason, "service_no_explicit_services")

    def test_one_found_service_is_not_chosen_while_another_needs_review(self):
        note = self.doctor_plan('אק"ג', "לא נדרש CT")
        self.assertEqual(self.refusal(note, needs_form17=False).reason, "service_needs_review")
        doc = build_referral(note, None, service_id="svc_ecg", needs_form17=False)  # the doctor chooses
        self.assertEqual(doc["service"]["service_id"], "svc_ecg")

    def test_the_same_service_in_two_statements_is_one_service(self):
        doc = build_referral(self.doctor_plan('אק"ג', "ECG"), None, needs_form17=False)
        self.assertEqual(doc["service"]["service_id"], "svc_ecg")

    # -- the doctor's explicit choice ---------------------------------------
    def test_a_manual_pick_may_be_any_catalog_service(self):
        note = self.doctor_plan("MRI של הברך")
        for service in self.catalog.services:
            with self.subTest(service.service_id):
                doc = build_referral(note, None, service_id=service.service_id, needs_form17=False)
                self.assertEqual(validate_document("referral", doc), [])
                self.assertEqual(doc["service"]["service_id"], service.service_id)
                self.assertEqual([(c["authority"], c["code"]) for c in doc["service"]["codes"]],
                                 [(c["authority"].lower(), c["code"]) for c in service.codes])

    def test_unknown_or_malformed_service_ids_are_refused(self):
        note = self.doctor_plan("MRI של הברך")
        for value in ("svc_nope", "MRI-0042", "", 42, True, ["svc_ecg"], b"svc_ecg"):
            with self.subTest(value=value):
                error = self.refusal(note, service_id=value, needs_form17=False)
                self.assertEqual((type(error), error.reason), (ReferralInputError, "unknown_service"))

    def test_a_flagged_service_cannot_be_forced_through_by_id(self):
        note = self.doctor_plan("אקו לב לילד")          # child echo: 93307 is adult TTE only
        self.assertEqual(self.refusal(note, service_id="svc_echo_tte_adult", needs_form17=False).reason,
                         "service_needs_review")
        negated = self.doctor_plan("לא נדרש MRI של הברך")
        self.assertEqual(self.refusal(negated, service_id="svc_mri_knee", needs_form17=False).reason,
                         "service_needs_review")

    # -- nothing invented ---------------------------------------------------
    def test_no_invented_numbers_phones_urls_or_amounts(self):
        note, transcript = self.p2_note("en")
        for form17 in (False, True):
            doc = build_referral(note, transcript, needs_form17=form17)
            skipped = {("schema_version",), ("encounter_id",), ("service", "service_id")}
            fixed_form17_text = "توجّه إلى السكرتيرة لإصدار טופס 17"   # "17" is the form's name, not a value
            found: list[str] = []

            def walk(value, path=()):
                if isinstance(value, dict):
                    for key, child in value.items():
                        walk(child, path + (key,))
                elif isinstance(value, list):
                    for child in value:
                        walk(child, path)
                elif isinstance(value, str) and path not in skipped and path[:2] != ("service", "name") \
                        and path != ("service", "codes", "code") and value != fixed_form17_text:
                    found.append(value)
            walk(doc)
            self.assertTrue(found)
            for text in found:
                self.assertIsNone(re.search(r"[0-9\u0660-\u0669\u06f0-\u06f9@]|https?:|www\.", text), text)
            self.assertEqual((doc["copay"]["amount"], doc["copay"]["exempt"]), (None, None))
            self.assertNotIn("booking_contact", doc)

    def test_the_input_is_not_modified(self):
        note, transcript = self.p2_note("he")
        before = copy.deepcopy((note, transcript))
        build_referral(note, transcript, needs_form17=True)
        self.assertEqual((note, transcript), before)

    # -- safety nets --------------------------------------------------------
    def test_unapproved_or_invalid_notes_raise_and_return_nothing(self):
        draft = approved_note([("doctor_statement", "MRI של הברך")], status="draft")
        with self.assertRaises(NoteNotApprovedError):
            build_referral(draft, None, needs_form17=False)
        invalid = self.doctor_plan("MRI של הברך")
        invalid["sections"] = []
        with self.assertRaises(InvalidNoteError):
            build_referral(invalid, None, needs_form17=False)

    def test_an_invalid_document_is_never_returned(self):
        fake = [ValidationIssue("/copay/amount", "value SECRET-PHI")]
        with mock.patch.object(referral_module, "validate", return_value=fake):
            with self.assertRaises(ReferralBuildError) as caught:
                build_referral(self.doctor_plan("MRI של הברך"), None, needs_form17=False)
        self.assertIn("/copay/amount", str(caught.exception))
        self.assertNotIn("SECRET", str(caught.exception))

    def test_refusals_carry_no_text(self):
        for note, kwargs in ((self.doctor_plan(SECRET + " MRI של הכתף"), {"needs_form17": False}),
                             (self.doctor_plan("MRI של הברך"), {"service_id": SECRET, "needs_form17": False}),
                             (self.doctor_plan(SECRET + " MRI של הברך"), {})):
            error = self.refusal(note, **kwargs)
            self.assertNotIn(SECRET, repr(error) + str(error.args))
            self.assertIsNone(error.__context__)
            self.assertRegex(error.reason, r"^[a-z][a-z0-9_]{0,47}$")

    def test_the_reason_codes_are_closed_sets(self):
        for cls in (ServiceNotResolved, ReferralInputError):
            with self.assertRaises(ValueError):
                cls("free text from a caller")

    # -- the team contract --------------------------------------------------
    def test_entry_point_matches_the_wiring_contract(self):
        import inspect
        from core import wiring
        params = inspect.signature(build_referral).parameters
        self.assertEqual(list(params)[:2], ["note", "transcript"])
        for name in ("service_id", "needs_form17"):
            self.assertEqual(params[name].kind, inspect.Parameter.KEYWORD_ONLY)
            self.assertIsNone(params[name].default)
        self.assertIs(wiring.load_modules(demo=True).referral_service, build_referral)


# --------------------------------------------------------------------------
# Orchestrator hook: refer(enc, decided_by, service_id=..., needs_form17=...)
# --------------------------------------------------------------------------
from core.orchestrator import ModuleRefusal, Orchestrator, OrchestratorConfig, State  # noqa: E402
from i18n.loader import Translator  # noqa: E402
from tests.harness import EID, FIXED, OrchestratorTestCase  # noqa: E402
from ui import layout  # noqa: E402

KNEE_MRI_ORDER = "بطلب تصوير رنين مغناطيسي للركبة."
KNEE_XRAY_ORDER = "رح أطلب صورة أشعة للركبة"


class ReferralChainBase(OrchestratorTestCase):
    """The real P2 drafter and the real build_referral behind the real orchestrator.

    The orchestrator is built directly: the shared harness wraps modules in a counter that
    accepts positional arguments only, so it would hide the keyword arguments under test.
    """

    def setUp(self) -> None:
        super().setUp()
        try:
            from documentation_agent.draft_note import draft_note
            from tests.test_documentation_rules import make_transcript
        except ImportError:
            self.skipTest("documentation_agent (P2) is not on this branch")
        self.draft_note = draft_note
        self.make_transcript = make_transcript
        patcher = mock.patch.dict("os.environ", {"RAFIQ_NOTE_LANGUAGE": "en"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.received: list[tuple[tuple, dict]] = []

    def orchestrator(self, *doctor_orders: str, referrals=build_referral) -> Orchestrator:
        orders = doctor_orders or (KNEE_MRI_ORDER,)
        transcript = self.make_transcript(("عندي وجع بالركبة من أسبوعين", "patient", "ar"),
                                          *((text, "doctor", "ar") for text in orders))

        def referral_service(*args, **kwargs):
            self.received.append((args, kwargs))
            return referrals(*args, **kwargs)

        return Orchestrator(
            transcriber=lambda eid, path: copy.deepcopy(transcript), note_drafter=self.draft_note,
            referral_service=referral_service, audit=self.audit,
            config=OrchestratorConfig(self.audio_root, max_retries=1, low_confidence_threshold=0.6,
                                      module_timeout_seconds=30.0, max_inflight_calls=16),
            clock=lambda: FIXED)

    def approved_encounter(self, orch: Orchestrator):
        enc = self.started(orch)
        self.assertTrue(orch.draft_note(enc).ok)
        self.assertTrue(orch.decide_note(enc, "approved", self.dr).ok)
        self.assertEqual(enc.state, State.NOTE_APPROVED)
        return enc

    @staticmethod
    def plan_statements(enc) -> list[dict]:
        return [st for sec in enc.note["sections"] if sec["name"] == "plan" for st in sec["statements"]]


class OrchestratorReferralHookTests(ReferralChainBase):
    # -- the whole chain ----------------------------------------------------------
    def test_the_chain_transcript_note_referral(self):
        for form17, handoff, next_step in ((False, 1, "referral_ready"), (True, 3, "secretary")):
            with self.subTest(needs_form17=form17):
                orch = self.orchestrator()
                enc = self.approved_encounter(orch)
                result = orch.refer(enc, self.dr, needs_form17=form17)
                self.assertTrue(result.ok, result.reasons)
                self.assertEqual(enc.state, State.REFERRAL_READY)
                self.assertEqual(validate_document("referral", enc.referral), [])
                self.assertEqual((enc.referral["schema_version"], enc.referral["doctor_approved"]), ("1.2", True))
                self.assertEqual((enc.referral["service"]["service_id"], enc.referral["handoff_type"],
                                  enc.referral["next_step"]), ("svc_mri_knee", handoff, next_step))
                event = [e for e in self.audit.events(EID) if e.event_type == "referral_created"][-1]
                self.assertEqual((event.actor, event.details), (self.dr, {
                    "service_id": "svc_mri_knee", "handoff_type": handoff, "needs_form17": form17}))
                self.assertTrue(self.audit.verify_chain().ok)

    def test_two_orders_need_the_doctors_choice(self):
        orch = self.orchestrator(KNEE_MRI_ORDER, KNEE_XRAY_ORDER)
        enc = self.approved_encounter(orch)
        self.assertEqual(orch.refer(enc, self.dr, needs_form17=False).reasons, ("service_multiple",))
        result = orch.refer(enc, self.dr, service_id="svc_xray_knee", needs_form17=False)
        self.assertTrue(result.ok, result.reasons)
        self.assertEqual(enc.referral["service"]["codes"][0]["code"], "73560")

    def test_the_audit_log_holds_no_note_text(self):
        orch = self.orchestrator()
        enc = self.approved_encounter(orch)
        self.assertTrue(orch.refer(enc, self.dr, needs_form17=True).ok)
        text = self.audit_text()
        for statement in [st["text"] for sec in enc.note["sections"] for st in sec["statements"]]:
            self.assertNotIn(statement, text)
        self.assertNotIn("السكرتيرة", text)

    # -- what the module receives ---------------------------------------------------
    def test_the_doctors_answers_reach_the_module_only_when_given(self):
        orch = self.orchestrator()
        enc = self.approved_encounter(orch)
        self.assertFalse(orch.refer(enc, self.dr).ok)   # no Form 17 answer
        self.assertFalse(orch.refer(enc).ok)
        self.assertTrue(orch.refer(enc, self.dr, service_id="svc_ecg", needs_form17=False).ok)
        (args1, kwargs1), (args2, kwargs2), (args3, kwargs3) = self.received
        self.assertEqual((len(args1), kwargs1, len(args2), kwargs2), (2, {}, 2, {}))   # the old two-argument call
        self.assertEqual((len(args3), kwargs3), (2, {"service_id": "svc_ecg", "needs_form17": False}))

    def test_a_module_that_takes_two_arguments_still_works(self):
        orch = self.build()   # the team's mock modules, called exactly as before
        enc = self.approved(orch)
        self.assertTrue(orch.refer(enc).ok)
        self.assertEqual(self.calls["referrals"], 1)

    def test_an_invalid_doctor_label_is_rejected_before_the_module_is_called(self):
        orch = self.orchestrator()
        enc = self.approved_encounter(orch)
        result = orch.refer(enc, "bad id!", needs_form17=False)
        self.assertEqual((result.ok, result.reasons), (False, ("invalid_decided_by",)))
        self.assertEqual((self.received, enc.state, enc.referral), ([], State.NOTE_APPROVED, None))

    def test_the_orchestrator_still_sets_doctor_approved(self):
        orch = self.orchestrator(referrals=lambda note, transcript, **kw: dict(
            build_referral(note, transcript, **kw), doctor_approved=False))
        enc = self.approved_encounter(orch)
        self.assertTrue(orch.refer(enc, self.dr, needs_form17=False).ok)
        self.assertTrue(enc.referral["doctor_approved"])

    # -- honest refusals ----------------------------------------------------------------
    def test_every_refusal_is_a_reason_not_a_module_failure(self):
        def reword(enc, text):
            self.plan_statements(enc)[0]["text"] = text

        def drop_plan(enc):
            enc.note["sections"] = [s for s in enc.note["sections"] if s["name"] != "plan"]

        cases = {
            "service_not_found": (lambda e: reword(e, "Clinician requests an MRI of the shoulder"), {"needs_form17": False}),
            "service_needs_review": (lambda e: reword(e, "Clinician requests an MRI of the knee with contrast"),
                                     {"needs_form17": False}),
            "service_no_explicit_services": (drop_plan, {"needs_form17": False}),
            "form17_answer_required": (lambda e: None, {}),
            "unknown_service": (lambda e: None, {"service_id": "svc_nope", "needs_form17": False}),
        }
        for reason, (prepare, kwargs) in cases.items():
            with self.subTest(reason):
                orch = self.orchestrator()
                enc = self.approved_encounter(orch)
                prepare(enc)
                result = orch.refer(enc, self.dr, **kwargs)
                self.assertEqual((result.ok, result.reasons), (False, (reason,)))
                self.assertEqual((enc.state, enc.referral), (State.NOTE_APPROVED, None))   # nothing changed
                refused = [e for e in self.audit.events(EID) if e.event_type == "module_refused"]
                self.assertEqual(refused[-1].details, {"module": "referral_service", "reason": reason})
                self.assertNotIn("module_failed", self.event_types())
                self.assertNotIn("referral_created", self.event_types())
                self.audit_cleanup()

    def audit_cleanup(self) -> None:
        """Each case uses a fresh audit log so events of one case cannot hide those of another."""
        from core.audit_log import AuditLog
        self.audit = AuditLog(self.root / f"audit_{len(list(self.root.glob('audit_*.db')))}.db", clock=lambda: FIXED)

    def test_a_service_that_needs_review_cannot_be_forced_by_id(self):
        orch = self.orchestrator()
        enc = self.approved_encounter(orch)
        self.plan_statements(enc)[0]["text"] = "Clinician requests an MRI of the knee with contrast"
        result = orch.refer(enc, self.dr, service_id="svc_mri_knee", needs_form17=False)
        self.assertEqual((result.ok, result.reasons), (False, ("service_needs_review",)))

    def test_a_refusal_is_not_retried_and_other_failures_are_still_module_failures(self):
        def refuse(note, transcript, **kwargs):
            raise ModuleRefusal("my_reason")

        orch = self.orchestrator(referrals=refuse)
        enc = self.approved_encounter(orch)
        result = orch.refer(enc, self.dr, needs_form17=False)
        self.assertEqual((result.reasons, len(self.received)), (("my_reason",), 1))   # max_retries is 1: still one call

        crash = self.orchestrator(referrals=lambda note, transcript, **kw: 1 / 0)
        enc2 = self.approved_encounter(crash)
        self.assertEqual(crash.refer(enc2, self.dr, needs_form17=False).reasons, ("module_failed:referral_service",))

    def test_a_refusal_reason_must_be_a_static_code(self):
        for bad in ("Patient Dana says no", "", "UPPER", "with space", "x" * 49, None, 7):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    ModuleRefusal(bad)
        self.assertEqual(ModuleRefusal("form17_answer_required").reason, "form17_answer_required")

    # -- messages ---------------------------------------------------------------------------
    def test_every_refusal_has_an_honest_message_in_all_three_languages(self):
        codes = ["service_" + c for c in ServiceNotResolved.CODES] + list(ReferralInputError.CODES)
        for lang in ("ar", "en", "he"):
            tr = Translator(lang)
            for code in codes:
                with self.subTest(lang=lang, code=code):
                    (message,) = layout.explain_reasons(tr, [code])
                    self.assertNotEqual(message, tr.t("reason.unknown"))
                    self.assertNotEqual(message, tr.t("reason.module_failed"))
                    self.assertGreater(len(message), 20)


if __name__ == "__main__":
    unittest.main()


# ==========================================================================
# Referral screen (ui/referral_screen.py), driven through a recording stand-in for streamlit
# ==========================================================================
import types  # noqa: E402


class _Rerun(Exception):
    """What ``st.rerun`` does in the stand-in: stop the script."""


class FakeStreamlit(types.ModuleType):
    """Records what the screen shows and returns the widget values a test chose.

    This is a stand-in, not streamlit: it proves the screen's logic and what it passes to the
    orchestrator, not how it looks. ``streamlit`` is not installed on every machine.
    """

    def __init__(self, *, clicked=(), radios=None, query=""):
        super().__init__("streamlit")
        self.shown: list[tuple[str, str]] = []
        self.clicked, self.radios, self.query = set(clicked), radios or {}, query
        self.radio_calls: list[dict] = []

    def text(self, text="", *a, **k):
        self.shown.append(("text", str(text)))

    def caption(self, text="", *a, **k):
        self.shown.append(("caption", str(text)))

    def subheader(self, text="", *a, **k):
        self.shown.append(("subheader", str(text)))

    def info(self, text="", *a, **k):
        self.shown.append(("info", str(text)))

    def warning(self, text="", *a, **k):
        self.shown.append(("warning", str(text)))

    def success(self, text="", *a, **k):
        self.shown.append(("success", str(text)))

    def error(self, text="", *a, **k):
        self.shown.append(("error", str(text)))

    def text_input(self, label, **kwargs):
        return self.query

    def radio(self, label, options, **kwargs):
        options = list(options)
        self.radio_calls.append({"options": options, **kwargs})
        key = kwargs["key"].split("_")[1]  # referral_service_<id> / referral_form17_<id>
        if key in self.radios:
            return self.radios[key]
        index = kwargs.get("index", 0)  # like streamlit: the preselected option, or nothing
        return options[index] if index is not None else None

    def button(self, label, key=None, **kwargs):
        return key.split("_")[1] in self.clicked  # referral_create_<id> / referral_none_<id>

    def columns(self, n):
        return [contextlib.nullcontext() for _ in range(n)]

    def rerun(self):
        raise _Rerun

    def messages(self, kind):
        return [t for k, t in self.shown if k == kind]


import contextlib  # noqa: E402


class ReferralScreenTests(ReferralChainBase):
    """The screen with the real orchestrator, the real build_referral and the real catalog."""

    def setUp(self) -> None:
        super().setUp()
        from ui import referral_screen
        self.screen = referral_screen

    def run_screen(self, orch, enc, *, lang="en", **fake_args):
        fake = FakeStreamlit(**fake_args)
        state = {layout.KEY_ENCOUNTER: enc, layout.KEY_DOCTOR: self.dr}
        ctx = layout.ScreenContext(tr=Translator(lang), orchestrator=orch, audit=self.audit, state=state)
        rerun = False
        with mock.patch.dict(sys.modules, {"streamlit": fake}):
            try:
                self.screen.render(ctx)
            except _Rerun:
                rerun = True
        return fake, ctx, rerun

    def test_suggestion_shows_its_code_as_unverified(self):
        orch = self.orchestrator()
        enc = self.approved_encounter(orch)
        fake, _, _ = self.run_screen(orch, enc)
        line = next(t for t in fake.messages("text") if "73721" in t)
        self.assertIn("MOH 73721", line)
        self.assertIn("unverified", line)
        self.assertNotIn("verified)", line.replace("unverified)", ""))
        self.assertEqual(self.plan_statements(enc)[0]["text"] in fake.messages("text"), True)

    def test_form17_has_no_default_and_the_step_refuses_without_an_answer(self):
        orch = self.orchestrator()
        enc = self.approved_encounter(orch)
        fake, ctx, rerun = self.run_screen(orch, enc, clicked={"create"})
        form17 = next(c for c in fake.radio_calls if c["key"].startswith("referral_form17_"))
        self.assertIsNone(form17["index"])
        self.assertFalse(rerun)
        self.assertEqual(ctx.encounter.state, State.NOTE_APPROVED)
        self.assertIn(Translator("en").t("reason.form17_answer_required"), fake.messages("error")[0])

    def test_the_answers_reach_build_referral_and_the_result_is_shown(self):
        for answer, shown_key, step in (("yes", "referral.go_secretary", "warning"), ("no", "referral.ready", "success")):
            with self.subTest(answer=answer):
                orch = self.orchestrator()
                self.received.clear()
                enc = self.approved_encounter(orch)
                _, ctx, rerun = self.run_screen(orch, enc, clicked={"create"}, radios={"form17": answer})
                self.assertTrue(rerun)
                self.assertEqual(ctx.encounter.state, State.REFERRAL_READY)
                self.assertEqual(self.received[-1][1], {"service_id": "svc_mri_knee", "needs_form17": answer == "yes"})
                for lang in ("ar", "en", "he"):
                    fake, _, _ = self.run_screen(orch, ctx.encounter, lang=lang)
                    self.assertEqual(fake.messages(step), [Translator(lang).t(shown_key)])
                    self.assertTrue(any("73721" in t for t in fake.messages("text")))

    def test_the_card_never_shows_a_made_up_value(self):
        orch = self.orchestrator()
        enc = self.approved_encounter(orch)
        _, ctx, _ = self.run_screen(orch, enc, clicked={"create"}, radios={"form17": "no"})
        fake, _, _ = self.run_screen(orch, ctx.encounter, lang="ar")
        card = [t for t in fake.messages("text") if "عند السكرتيرة" in t]
        self.assertEqual(len(card), 4 + 1)  # four card fields and the location
        self.assertFalse([t for t in fake.messages("text") if re.search(r"\d+\s*(₪|ILS|שקל|شيكل)", t)])

    def test_two_orders_need_a_pick_and_nothing_is_preselected(self):
        orch = self.orchestrator(KNEE_MRI_ORDER, KNEE_XRAY_ORDER)
        enc = self.approved_encounter(orch)
        fake, ctx, rerun = self.run_screen(orch, enc, clicked={"create"}, radios={"form17": "no"})
        service = next(c for c in fake.radio_calls if c["key"].startswith("referral_service_"))
        self.assertEqual(sorted(service["options"]), ["svc_mri_knee", "svc_xray_knee"])
        self.assertIsNone(service["index"])
        self.assertFalse(rerun)
        self.assertIn(Translator("en").t("reason.service_multiple"), fake.messages("error")[0])
        _, ctx, rerun = self.run_screen(orch, enc, clicked={"create"},
                                        radios={"form17": "no", "service": "svc_xray_knee"})
        self.assertTrue(rerun)
        self.assertEqual(ctx.encounter.referral["service"]["codes"][0]["code"], "73560")

    def test_manual_search_offers_a_service_the_plan_did_not_name(self):
        orch = self.orchestrator()
        enc = self.approved_encounter(orch)
        fake, _, _ = self.run_screen(orch, enc, query="צילום ברך")
        service = next(c for c in fake.radio_calls if c["key"].startswith("referral_service_"))
        self.assertIn("svc_xray_knee", service["options"])
        _, ctx, rerun = self.run_screen(orch, enc, query="צילום ברך", clicked={"create"},
                                        radios={"form17": "no", "service": "svc_xray_knee"})
        self.assertTrue(rerun)
        self.assertEqual(ctx.encounter.referral["service"]["service_id"], "svc_xray_knee")

    def test_both_buttons_at_once_do_nothing(self):
        orch = self.orchestrator()
        enc = self.approved_encounter(orch)
        fake, ctx, rerun = self.run_screen(orch, enc, clicked={"create", "none"}, radios={"form17": "no"})
        self.assertFalse(rerun)
        self.assertEqual(ctx.encounter.state, State.NOTE_APPROVED)
        self.assertIn(Translator("en").t("reason.invalid_decision"), fake.messages("error")[0])

    def test_no_referral_needed_completes_through_the_orchestrator(self):
        orch = self.orchestrator()
        enc = self.approved_encounter(orch)
        _, ctx, rerun = self.run_screen(orch, enc, clicked={"none"})
        self.assertTrue(rerun)
        self.assertEqual(ctx.encounter.state, State.COMPLETED)

    def test_before_approval_the_screen_offers_nothing(self):
        orch = self.orchestrator()
        enc = self.started(orch)
        fake, _, _ = self.run_screen(orch, enc, clicked={"create"})
        self.assertEqual(fake.radio_calls, [])
        self.assertEqual(fake.messages("info"), [Translator("en").t("referral.approve_first")])

    def test_the_screen_renders_no_markdown_or_html_and_a_crash_shows_no_text(self):
        source = Path(self.screen.__file__).read_text(encoding="utf-8")
        self.assertNotIn("unsafe_allow_html", source)
        self.assertFalse(re.search(r"st\.(markdown|write|html)\(", source))

        def crashing(note, transcript, **kwargs):
            raise ValueError(note["sections"][0]["statements"][0]["text"])  # carries note text
        orch = self.orchestrator(referrals=crashing)
        enc = self.approved_encounter(orch)
        fake, ctx, rerun = self.run_screen(orch, enc, clicked={"create"}, radios={"form17": "no"})
        self.assertFalse(rerun)
        self.assertEqual(ctx.encounter.state, State.NOTE_APPROVED)
        shown = " ".join(t for _, t in fake.shown if t not in fake.messages("text"))
        self.assertNotIn(self.plan_statements(enc)[0]["text"], " ".join(fake.messages("error")))
        self.assertTrue(shown)
