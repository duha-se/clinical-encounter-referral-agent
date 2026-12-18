"""Build the Services Guide catalog database (``services_guide/services.db``).

This script is the only writer of the catalog. At runtime the Services Guide
opens the database read-only; to change the catalog, edit this script and
rebuild. The build must be reproducible: the same script always yields the
same database content, so seed data carries fixed values (``recorded_on`` is
a literal date written in the seed data, never the current date).

Current scope: the schema plus twelve services (the ten pilot services and two knee
services for the P2 demo plan), their MoH
tariff codes and team-proposed search keywords (Arabic, Hebrew, English).

Design rules enforced by the schema:

* ``STRICT`` tables, so values of the wrong type are rejected.
* Stored text is already trimmed (``x = trim(x)``), and lengths are measured on
  the stored value, so names always satisfy ``referral.schema.json``
  (``maxLength: 200``).
* ``service_id`` and ``code`` use the exact character sets of
  ``referral.schema.json``.
* A code belongs to exactly one authority (MOH, CLALIT, HOSPITAL); hospital
  codes must name the hospital (``issuer``), other authorities must not.
* ``verified`` requires a source URL and a verification date; ``illustrative``
  and ``unverified`` codes may not carry a verification date (no invented dates).
* One authority/issuer code maps to one service only. The unique index uses
  ``COALESCE(issuer, '')`` because SQLite treats NULLs as distinct in UNIQUE.

Usage (regenerates ``services_guide/services.db``)::

    python -m services_guide.seed_services
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from services_guide.normalization import normalize

SCHEMA_VERSION = 1
MIN_SQLITE_VERSION = (3, 37, 0)  # STRICT tables need SQLite 3.37+
DEFAULT_DB_PATH = Path(__file__).resolve().parent / "services.db"

SCHEMA_SQL = f"""
BEGIN;

CREATE TABLE services (
    service_id  TEXT PRIMARY KEY
                CHECK (length(service_id) BETWEEN 1 AND 32
                       AND service_id NOT GLOB '*[^A-Za-z0-9_-]*'),
    name_ar     TEXT NOT NULL CHECK (name_ar = trim(name_ar) AND length(name_ar) BETWEEN 1 AND 200),
    name_he     TEXT NOT NULL CHECK (name_he = trim(name_he) AND length(name_he) BETWEEN 1 AND 200),
    name_en     TEXT NOT NULL CHECK (name_en = trim(name_en) AND length(name_en) BETWEEN 1 AND 200),
    category    TEXT NOT NULL
                CHECK (category IN ('imaging', 'lab', 'specialist', 'procedure'))
) STRICT;

CREATE TABLE service_keywords (
    keyword_id   INTEGER PRIMARY KEY,
    service_id   TEXT NOT NULL REFERENCES services(service_id) ON DELETE CASCADE,
    lang         TEXT NOT NULL CHECK (lang IN ('ar', 'he', 'en')),
    keyword      TEXT NOT NULL CHECK (keyword = trim(keyword) AND length(keyword) BETWEEN 1 AND 100),
    keyword_norm TEXT NOT NULL
                 CHECK (keyword_norm = trim(keyword_norm) AND length(keyword_norm) BETWEEN 1 AND 100),
    UNIQUE (service_id, lang, keyword_norm)
) STRICT;

CREATE TABLE service_codes (
    code_id             INTEGER PRIMARY KEY,
    service_id          TEXT NOT NULL REFERENCES services(service_id) ON DELETE CASCADE,
    authority           TEXT NOT NULL CHECK (authority IN ('MOH', 'CLALIT', 'HOSPITAL')),
    issuer              TEXT CHECK (issuer IS NULL OR (issuer = trim(issuer) AND length(issuer) >= 1)),
    code                TEXT NOT NULL
                        CHECK (length(code) BETWEEN 1 AND 32
                               AND code NOT GLOB '*[^A-Za-z0-9._-]*'),
    source_name         TEXT NOT NULL CHECK (source_name = trim(source_name) AND length(source_name) >= 1),
    source_url          TEXT CHECK (source_url IS NULL OR source_url LIKE 'https://%'),
    verified_on         TEXT CHECK (verified_on IS NULL OR date(verified_on) IS verified_on),
    verification_status TEXT NOT NULL
                        CHECK (verification_status IN ('verified', 'illustrative', 'unverified')),
    recorded_on         TEXT NOT NULL CHECK (date(recorded_on) IS recorded_on),

    -- Hospital codes must name the hospital; other authorities must not have an issuer.
    CHECK ((authority = 'HOSPITAL') = (issuer IS NOT NULL)),
    -- "verified" is a claim that needs evidence: a source URL and a verification date.
    CHECK (verification_status <> 'verified'
           OR (source_url IS NOT NULL AND verified_on IS NOT NULL)),
    -- An unverified or illustrative code cannot have a verification date.
    CHECK (verification_status = 'verified' OR verified_on IS NULL)
) STRICT;

-- One authority/issuer code maps to one service. COALESCE makes NULL issuers compare equal.
CREATE UNIQUE INDEX uq_codes_authority_issuer_code
    ON service_codes (authority, COALESCE(issuer, ''), code);

CREATE INDEX idx_codes_service ON service_codes (service_id, authority);

PRAGMA user_version = {int(SCHEMA_VERSION)};

COMMIT;
"""


# --------------------------------------------------------------------------
# Seed data: ten pilot services + knee MRI and knee X-ray (P2 demo plan)
# --------------------------------------------------------------------------
# Provenance of every value (keep these categories separate):
#
# * ``moh_code``: the MoH tariff code, checked to occur exactly once in both
#   official files (Hebrew and English editions, effective 01/12/2026). These
#   are MoH codes only, never Clalit codes.
# * ``name_he`` / ``name_en``: display names shortened from the official MoH
#   names (no translation). The full official names are quoted in the comment
#   above each service.
# * ``name_ar``: a proposed Arabic translation (no official Arabic source
#   exists). Needs review.
# * ``keywords``: search synonyms proposed by the team. They are not names and
#   do not come from the source. Needs review.
#
# Matching guard (decision 6): keywords deliberately exclude terms that belong
# to other MoH codes or would match conflicting requests, e.g. bare "MRI",
# "CTA" (code L1040), child echo (L3307) or "population at risk" colonoscopy
# (45378). The conflict check itself belongs to the search stage.
#
# Verification: the official source URL and the date it was checked are not
# known yet, so every code is ``unverified`` with no URL and no verification
# date. Nothing here may be marked ``verified`` until both are supplied.

MOH_SOURCE_NAME = (
    "Ministry of Health Price List for Ambulatory and Hospitalization Services, effective 01/12/2026"
)
RECORDED_ON = "2026-12-16"  # the date these code records were entered (a literal, for reproducibility)

SERVICES: tuple[dict, ...] = (
    # 95812 | HE: "EEG, אלקטרואנצפלוגרם" | EN: "EEG (Electroencephalogram)"
    {
        "service_id": "svc_eeg",
        "category": "procedure",
        "name_ar": "تخطيط كهربائية الدماغ (EEG)",
        "name_he": "EEG, אלקטרואנצפלוגרם",
        "name_en": "EEG (Electroencephalogram)",
        "moh_code": "95812",
        "keywords": {
            "ar": ("تخطيط دماغ", "تخطيط مخ", "EEG"),
            "he": ("EEG", "אלקטרואנצפלוגרם", "בדיקת EEG"),
            "en": ("EEG", "electroencephalogram"),
        },
    },
    # 95822 | HE: "EEG, אלקטרואנצפלוגרם, בשינה" | EN: "EEG (Electroencephalogram), sleep"
    {
        "service_id": "svc_eeg_sleep",
        "category": "procedure",
        "name_ar": "تخطيط كهربائية الدماغ أثناء النوم",
        "name_he": "EEG, אלקטרואנצפלוגרם, בשינה",
        "name_en": "EEG (Electroencephalogram), sleep",
        "moh_code": "95822",
        "keywords": {
            "ar": ("تخطيط دماغ بالنوم", "EEG نوم"),
            "he": ("EEG שינה", "EEG בשינה"),
            "en": ("sleep EEG",),
        },
    },
    # 70551 | HE: "MRI מוח, כולל גזע המוח" | EN: "Brain/brain stem MRI, without contrast material"
    # Source note (decision 2): the English edition states "without contrast
    # material"; the Hebrew edition does not mention contrast. name_en and
    # name_ar keep "without contrast"; name_he stays the official Hebrew text
    # (no invented Hebrew wording). The schema has no notes column, so this
    # note is kept here only.
    {
        "service_id": "svc_mri_brain",
        "category": "imaging",
        "name_ar": "تصوير رنين مغناطيسي للدماغ وجذع الدماغ، دون مادة تباين",
        "name_he": "MRI מוח, כולל גזע המוח",
        "name_en": "Brain/brain stem MRI, without contrast material",
        "moh_code": "70551",
        "keywords": {
            "ar": ("رنين دماغ", "رنين مغناطيسي للرأس", "MRI دماغ", "صورة رنين للراس"),
            "he": ("MRI מוח", "MRI ראש", "תהודה מגנטית מוח"),
            "en": ("brain MRI", "head MRI"),
        },
    },
    # L1039 | HE: "CT, טומוגרפיה ממוחשבת, למעט בדיקות להן קוד מיוחד"
    #       | EN: "CT (Computed Tomography), excluding tests with specific code"
    {
        "service_id": "svc_ct",
        "category": "imaging",
        "name_ar": "تصوير مقطعي محوسب (CT)",
        "name_he": "CT, טומוגרפיה ממוחשבת",
        "name_en": "CT (Computed Tomography)",
        "moh_code": "L1039",
        "keywords": {
            "ar": ("صورة طبقية", "CT", "تصوير مقطعي"),
            "he": ("CT", "סי טי", "טומוגרפיה ממוחשבת"),
            "en": ("CT", "CT scan", "computed tomography"),
        },
    },
    # 93880 | HE: "דופלקס עורקי הצואר, דו צדדי" | EN: "Cervical arteries duplex, bilateral"
    # The source spells צואר; modern spelling is צוואר. Both are keywords.
    {
        "service_id": "svc_duplex_neck_arteries",
        "category": "imaging",
        "name_ar": "دوبلكس لشرايين العنق، للجهتين",
        "name_he": "דופלקס עורקי הצואר, דו צדדי",
        "name_en": "Cervical arteries duplex, bilateral",
        "moh_code": "93880",
        "keywords": {
            "ar": ("دوبلكس رقبة", "دوبلكس شرايين الرقبة", "دوبلكس كاروتيد"),
            "he": ("דופלקס צוואר", "דופלקס צואר", "דופלקס עורקי הצוואר", "דופלקס עורקי הצואר",
                   "דופלקס קרוטידים"),
            "en": ("carotid duplex", "neck arteries duplex", "carotid doppler"),
        },
    },
    # 93307 | HE: "אקוקרדיוגרפיה חיצונית, TTE, מבוגר" | EN: "TTE (transthoracic echocardiography), adult"
    {
        "service_id": "svc_echo_tte_adult",
        "category": "imaging",
        "name_ar": "تخطيط صدى القلب عبر الصدر (TTE)، للبالغين",
        "name_he": "אקוקרדיוגרפיה חיצונית, TTE, מבוגר",
        "name_en": "TTE (transthoracic echocardiography), adult",
        "moh_code": "93307",
        "keywords": {
            "ar": ("إيكو قلب", "صورة إيكو", "تخطيط صدى القلب"),
            "he": ("אקו לב", "אקוקרדיוגרפיה", "TTE"),
            "en": ("echo", "echocardiogram", "TTE"),
        },
    },
    # L5378 | HE: "קולונוסקופיה גמישה אבחנתית, עם/ללא לקיחת דגימה"
    #       | EN: "Colonoscopy, flexible, diagnostic, with/without collection of specimen"
    # Decision 1: L5378 is used; 45378 ("population at risk") is not in the catalog.
    {
        "service_id": "svc_colonoscopy_diag",
        "category": "procedure",
        "name_ar": "تنظير قولون تشخيصي مرن",
        "name_he": "קולונוסקופיה גמישה אבחנתית",
        "name_en": "Colonoscopy, flexible, diagnostic",
        "moh_code": "L5378",
        "keywords": {
            "ar": ("تنظير قولون", "كولونوسكوبي", "منظار تحت"),
            "he": ("קולונוסקופיה",),
            "en": ("colonoscopy",),
        },
    },
    # 77056 | HE: "ממוגרפיה דו צדדית" | EN: "Mammography, bilateral"
    {
        "service_id": "svc_mammography_bilat",
        "category": "imaging",
        "name_ar": "تصوير الثدي الشعاعي (ماموغرافيا)، للجهتين",
        "name_he": "ממוגרפיה דו צדדית",
        "name_en": "Mammography, bilateral",
        "moh_code": "77056",
        "keywords": {
            "ar": ("ماموغرافيا", "صورة ثدي", "تصوير ثدي"),
            "he": ("ממוגרפיה",),
            "en": ("mammography", "mammogram"),
        },
    },
    # 76700 | HE: "US בטן, למעט סקר לאבחון מפרצת אאורטה, עם תיעוד תמונות"
    #       | EN: "Abdominal US, excluding screening for aortic aneurysm diagnosis, with image documentation"
    {
        "service_id": "svc_us_abdomen",
        "category": "imaging",
        "name_ar": "تصوير البطن بالموجات فوق الصوتية",
        "name_he": "US בטן",
        "name_en": "Abdominal US",
        "moh_code": "76700",
        "keywords": {
            "ar": ("ألتراساوند بطن", "صورة تلفزيون للبطن", "أمواج فوق صوتية للبطن"),
            "he": ("אולטרסאונד בטן", "US בטן"),
            "en": ("abdominal ultrasound", "abdominal US"),
        },
    },
    # 93000 | HE: "ECG, אלקטרוקרדיוגרם, כולל פענוח ודוח"
    #       | EN: "ECG (Electrocardiogram), including interpretation and report"
    {
        "service_id": "svc_ecg",
        "category": "procedure",
        "name_ar": "تخطيط كهربائية القلب (ECG) مع التفسير والتقرير",
        "name_he": "ECG, אלקטרוקרדיוגרם, כולל פענוח ודוח",
        "name_en": "ECG (Electrocardiogram), including interpretation and report",
        "moh_code": "93000",
        "keywords": {
            "ar": ("تخطيط قلب", "ECG"),
            "he": ('אק"ג', "א.ק.ג", "ECG"),
            "en": ("ECG", "EKG", "electrocardiogram"),
        },
    },
    # Added 2026-12-18 so the P2 demo plan (knee MRI / knee X-ray) resolves.
    #
    # 73721 | HE: "MRI מפרקי הגף התחתון, לנבדק ליום"
    #       | EN: "Lower extremity joints MRI, without contrast material, per patient"
    # The MoH list has no knee-specific MRI code: 73721 is the general code for MRI
    # of the lower-extremity joints (the knee is one of them), without contrast only.
    # Mapping "knee MRI" to it was approved by the user; the names stay the official
    # ones, so the display never claims a knee-only code. With contrast has no code
    # in the list; MRA is 73725 (both go to needs_review, see search_tool).
    {
        "service_id": "svc_mri_knee",
        "category": "imaging",
        "name_ar": "تصوير رنين مغناطيسي لمفاصل الطرف السفلي، دون مادة تباين",
        "name_he": "MRI מפרקי הגף התחתון",
        "name_en": "Lower extremity joints MRI, without contrast material",
        "moh_code": "73721",
        "keywords": {
            "ar": ("رنين ركبة", "رنين مغناطيسي للركبة", "MRI ركبة", "صورة رنين للركبة"),
            "he": ("MRI ברך", "MRI של הברך", "תהודה מגנטית ברך"),
            "en": ("knee MRI", "MRI of the knee", "MRI knee"),
        },
    },
    # 73560 | HE: "צילום ברך, עד שני מבטים, לצד"
    #       | EN: "Knee radiologic examination, up to two views, per side"
    # A third or further view is 73562 and knee arthrography is 73580 (needs_review).
    {
        "service_id": "svc_xray_knee",
        "category": "imaging",
        "name_ar": "تصوير شعاعي للركبة، حتى منظرين، لكل جهة",
        "name_he": "צילום ברך, עד שני מבטים, לצד",
        "name_en": "Knee radiologic examination, up to two views, per side",
        "moh_code": "73560",
        "keywords": {
            "ar": ("صورة ركبة", "صورة أشعة للركبة", "أشعة ركبة", "صورة أشعة ركبة"),
            "he": ("צילום ברך", "צילום רנטגן של הברך", "רנטגן ברך"),
            "en": ("knee X-ray", "X-ray of the knee", "knee radiograph"),
        },
    },
)


class SeedError(RuntimeError):
    """The catalog database could not be built or replaced."""


def check_sqlite_version(version: tuple[int, ...] = sqlite3.sqlite_version_info) -> None:
    """Fail clearly when SQLite is too old for STRICT tables."""
    if tuple(version) < MIN_SQLITE_VERSION:
        needed = ".".join(map(str, MIN_SQLITE_VERSION))
        found = ".".join(map(str, version))
        raise SeedError(f"SQLite {needed} or newer is required (found {found})")


def open_build_connection(path: str | os.PathLike[str]) -> sqlite3.Connection:
    """Open a writable connection for building, with foreign keys enforced.

    ``PRAGMA foreign_keys`` has no effect inside a transaction, so it is set
    right after connecting, in autocommit mode, before any transaction starts.
    The caller must close the connection.
    """
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise SeedError("SQLite foreign key enforcement could not be enabled")
    except BaseException:
        conn.close()
        raise
    return conn


def create_schema(conn: sqlite3.Connection) -> None:
    """Create all tables and indexes in one transaction and set ``user_version``."""
    if conn.in_transaction:
        raise SeedError("create_schema must run outside a transaction")
    conn.executescript(SCHEMA_SQL)


def insert_seed_data(conn: sqlite3.Connection, services: tuple[dict, ...] = SERVICES) -> None:
    """Insert services, keywords and MoH codes in one transaction (all or nothing).

    All statements are parameterized. ``keyword_norm`` is computed with the
    same ``normalize()`` the search will use. Duplicate codes or keywords are
    rejected by the schema's UNIQUE constraints, which rolls everything back.
    """
    if conn.in_transaction:
        raise SeedError("insert_seed_data must run outside a transaction")
    conn.execute("BEGIN")
    try:
        for svc in services:
            conn.execute(
                "INSERT INTO services (service_id, name_ar, name_he, name_en, category) "
                "VALUES (?, ?, ?, ?, ?)",
                (svc["service_id"], svc["name_ar"], svc["name_he"], svc["name_en"], svc["category"]),
            )
            for lang, words in svc["keywords"].items():
                for word in words:
                    conn.execute(
                        "INSERT INTO service_keywords (service_id, lang, keyword, keyword_norm) "
                        "VALUES (?, ?, ?, ?)",
                        (svc["service_id"], lang, word, normalize(word)),
                    )
            conn.execute(
                "INSERT INTO service_codes (service_id, authority, issuer, code, source_name, "
                "source_url, verified_on, verification_status, recorded_on) "
                "VALUES (?, 'MOH', NULL, ?, ?, NULL, NULL, 'unverified', ?)",
                (svc["service_id"], svc["moh_code"], MOH_SOURCE_NAME, RECORDED_ON),
            )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def build_database(destination: str | os.PathLike[str] = DEFAULT_DB_PATH, *, seed: bool = True) -> Path:
    """Build a fresh catalog and atomically replace ``destination`` with it.

    ``seed=False`` builds the schema only (used by the schema tests).

    The new database is written to a temporary file in the destination's own
    directory (``os.replace`` is atomic only within one file system), checked,
    and then moved into place. On any failure the temporary file is removed and
    an existing database is left untouched.
    """
    check_sqlite_version()
    target = Path(destination).resolve()
    if not target.parent.is_dir():
        raise SeedError("the destination directory does not exist")

    fd, tmp_name = tempfile.mkstemp(prefix=".services-", suffix=".db.tmp", dir=target.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with closing(open_build_connection(tmp_path)) as conn:
            create_schema(conn)
            if seed:
                insert_seed_data(conn)
            conn.execute("PRAGMA journal_mode = DELETE")  # no -wal/-shm side files
            if conn.execute("PRAGMA foreign_key_check").fetchall():
                raise SeedError("foreign key check failed")
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise SeedError("integrity check failed")
        try:
            os.replace(tmp_path, target)
        except PermissionError as exc:
            raise SeedError(
                f"cannot replace {target.name}: the file is open or locked "
                "(close the app or anything using it; OneDrive sync can also lock files) and retry"
            ) from exc
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def main() -> None:
    path = build_database()
    # Print only the file name: the full path may contain characters (e.g. Arabic)
    # that a Windows console code page cannot encode.
    print(f"Built {path.parent.name}/{path.name} with {len(SERVICES)} services")


if __name__ == "__main__":
    main()
