"""MoH price list and hybrid search: loading, code guardrail, contrast and negation, Form 17, the 12 curated.

Most tests use a small synthetic price list, so they run without the local CSV. Its names and prices are made up.
``RealListTests`` needs services_guide/data/ and ``RealModelTests`` also the built embedding cache; both skip otherwise.
"""
from __future__ import annotations

import csv
import os
from pathlib import Path

import numpy as np
import pytest

from core.validate_schemas import validate
from services_guide import moh_catalog, moh_index, rag_search
from services_guide.moh_catalog import MohTableError, load_table
from services_guide.moh_index import MohIndex
from services_guide.referral import (TARIFF_LABEL_AR, ReferralInputError, ServiceNotResolved, build_referral,
                                     referral_extras)
from services_guide.search_tool import default_catalog, match_plan, search_services, select_service
from services_guide.seed_services import SERVICES
from tests.test_services_guide import approved_note

REAL_CSV = next((p for p in moh_catalog.CSV_PATHS if p.is_file()), None)
CURATED_CODES = {s["service_id"]: s["moh_code"] for s in SERVICES}
LONG_NAME = "Synthetic very long procedure " + "word " * 50

# code, he, en, ar, A, B, C
ROWS = [
    ("73721", "MRI מפרקי הגף התחתון", "Lower extremity joints MRI, without contrast material",
     "رنين مغناطيسي لمفاصل الطرف السفلي، بدون مادة تباين", 11, 12, 13),
    ("70551", "MRI מוח", "Brain MRI, without contrast material", "رنين مغناطيسي للدماغ، بدون مادة تباين", 1, 2, 3),
    ("93000", "ECG", "ECG (Electrocardiogram)", "تخطيط كهربية القلب", 5, 6, 7),
    ("01996", "שיכוך כאב כרוני", "Chronic pain day care", "رعاية نهارية للألم المزمن", 100, 200, 300),
    ("L0550", "MRI ארתרוגרפיה, עם חומר ניגוד", "MRI arthrography, with contrast material",
     "تصوير المفصل بالرنين المغناطيسي، بمادة ظليلة", 21, 22, 23),
    ("71550", "MRI בית החזה", "Thoracic MRI, without contrast material", "رنين مغناطيسي للصدر، بدون مادة تباين",
     31, 32, 33),
    ("L9999", "פעולה ארוכה", LONG_NAME.strip(), "إجراء طويل جدا", "", 42, 43),
]


def write_csv(path: Path, rows=ROWS, columns=moh_catalog.COLUMNS) -> Path:
    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        for code, he, en, ar, a, b, c in rows:
            writer.writerow([code, he, en, ar, a, b, c, 999, "machine_unreviewed", "2026-12-01"][:len(columns)])
    return path


@pytest.fixture
def table(tmp_path, monkeypatch):
    monkeypatch.setenv(moh_catalog.CSV_ENV, str(write_csv(tmp_path / "list.csv")))
    return moh_catalog.default_table()


@pytest.fixture
def index(table):
    return MohIndex(table, default_catalog(), semantic=False)


def find(query, index):
    return rag_search.search(query, index=index)


def codes(result, key="candidates"):
    return [entry["code"] for entry in result[key]]


def excluded(result):
    return [entry["service_id"] for entry in result["excluded"]]


def note_for(text="Synthetic follow up"):
    return approved_note([("doctor_statement", text)])


# ---- loading --------------------------------------------------------------------------------------------------
def test_codes_stay_text_and_empty_prices_stay_empty(table):
    assert table.get("01996").code == "01996" and table.get("1996") is None
    assert table.get("L9999").prices["price_A"] is None and table.get("L9999").prices["price_B"] == 42
    assert "price_A: 1 empty L9999" in moh_catalog.report(table)


@pytest.mark.parametrize("rows", [
    ROWS + [ROWS[0]],                                         # duplicate code
    [("73721", "א", "a", "ا", "12.5", 1, 1)],                 # not a whole number
    [("73721", "א", "", "ا", 1, 1, 1)],                       # empty name
    [("7 37", "א", "a", "ا", 1, 1, 1)],                       # bad code
    [],
])
def test_a_doubtful_file_is_refused_whole(tmp_path, rows):
    with pytest.raises(MohTableError):
        load_table(write_csv(tmp_path / "bad.csv", rows))


def test_a_missing_column_is_refused(tmp_path):
    with pytest.raises(MohTableError):
        load_table(write_csv(tmp_path / "bad.csv", columns=moh_catalog.COLUMNS[:-1]))


def test_without_the_file_only_the_curated_services_exist(tmp_path, monkeypatch):
    monkeypatch.setenv(moh_catalog.CSV_ENV, str(tmp_path / "absent.csv"))
    assert moh_index.default_index() is None
    result = rag_search.search("MRI knee")
    assert result["status"] == "found" and codes(result, "matches") == ["73721"] and result["semantic"] == "off"
    with pytest.raises(LookupError):
        select_service("moh_01996")


# ---- code guardrail --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("service_id", ["moh_99999", "moh_1996", "moh_", "moh_l9999", "moh_73721"])
def test_a_code_that_is_not_in_the_table_is_refused(table, service_id):
    """``moh_73721`` is refused too: a curated code is chosen under its own id, with its own rules."""
    with pytest.raises(LookupError):
        select_service(service_id)
    with pytest.raises(ReferralInputError):
        build_referral(note_for(), service_id=service_id, needs_form17=False)


def test_a_whole_typed_code_matches_it_and_an_invented_one_gives_nothing(index):
    result = find("01996", index)
    assert result["status"] == "found" and result["matches"][0]["codes"][0]["code"] == "01996"
    nothing = find("99999", index)
    assert nothing["status"] == "not_found" and nothing["matches"] == nothing["candidates"] == []
    assert nothing["message"]


# ---- candidates only -------------------------------------------------------------------------------------------
def test_price_list_results_are_candidates_with_the_flat_fields_and_no_codes(index):
    result = find("thoracic MRI", index)
    assert result["status"] == "candidates" and result["matches"] == []
    entry = result["candidates"][0]
    assert entry["service_id"] == "moh_71550" and entry["requires_doctor_selection"] and "codes" not in entry
    assert entry["name_ar_source"] == "machine_unreviewed" and entry["matched_parts"]
    assert {"code", "name_ar", "name_en", "name_he", "score"} <= set(entry)


def test_curated_services_come_first_with_their_boost(index):
    result = find("MRI", index)
    ids = [c["service_id"] for c in result["candidates"] + result["matches"]]
    assert "svc_mri_knee" in ids and "moh_71550" in ids
    scores = [c["score"] for c in result["matches"] + result["candidates"]]
    assert scores == sorted(scores, reverse=True)


# ---- contrast and negation -------------------------------------------------------------------------------------
@pytest.mark.parametrize("query", ["MRI بدون صبغة", "MRI without contrast", "MRI ללא חומר ניגוד"])
def test_without_contrast_offers_the_plain_ones_and_drops_the_contrast_ones(index, query):
    result = find(query, index)
    assert result["status"] in ("candidates", "found")
    shown = codes(result, "matches") + codes(result)
    assert "73721" in shown and "71550" in shown and "L0550" not in shown


@pytest.mark.parametrize("query", ["MRI مع صبغة", "MRI with contrast", "MRI עם חומר ניגוד"])
def test_with_contrast_needs_review_and_never_offers_a_without_contrast_service(index, query):
    result = find(query, index)
    assert result["status"] == "needs_review"
    shown = codes(result, "matches") + codes(result)
    assert shown[0] == "L0550" and not {"73721", "70551", "71550"} & set(shown)
    assert {"svc_mri_knee", "moh_71550"} <= set(excluded(result))
    assert all("code" not in e and "codes" not in e for e in result["excluded"])


@pytest.mark.parametrize("query", ["رنين الركبة مع صبغة", "MRI knee with contrast", "ברך MRI עם חומר ניגוד"])
def test_knee_mri_with_contrast_is_never_73721(index, query):
    result = find(query, index)
    assert result["status"] == "needs_review" and "73721" not in codes(result, "matches") + codes(result)
    assert "svc_mri_knee" in excluded(result)


@pytest.mark.parametrize("query", ["MRI ما", "no MRI", "לא צריך MRI"])
def test_a_negated_search_offers_nothing(index, query):
    result = find(query, index)
    assert result["status"] == "needs_review" and result["candidates"] == [] and result["matches"] == []


def test_contrast_words_of_queries_and_names():
    of = lambda text: rag_search.contrast_of_query(rag_search._prepare(text))
    assert (of("بدون صبغة"), of("مع صبغة"), of("MRI contrast"), of("ECG")) == ("without", "with", "with", None)
    assert of("with contrast and without contrast") == "both"


# ---- similarity threshold --------------------------------------------------------------------------------------
class FakeEmbedder:
    """Unit vectors: a query is ``similarity`` close to the services whose text holds the marker."""

    name = "fake"

    def __init__(self, similarity: float):
        self.similarity = similarity

    def encode(self, texts):
        out = []
        for text in texts:
            if text.startswith("query: "):
                out.append([1.0, 0.0])
            else:
                s = self.similarity if "Thoracic MRI" in text else 0.1
                out.append([s, float(np.sqrt(1 - s * s))])
        return np.array(out, dtype=np.float32)


def similar_index(table, tmp_path, monkeypatch, similarity):
    monkeypatch.setenv(moh_index.CACHE_ENV, str(tmp_path / f"cache{similarity}"))
    monkeypatch.setenv(moh_index.SEMANTIC_ENV, "1")
    index = MohIndex(table, default_catalog(), embedder=FakeEmbedder(similarity))
    index.warm(wait=True)
    assert index.state == "ready"
    return index


def test_a_weak_similarity_is_not_shown(table, tmp_path, monkeypatch):
    weak = similar_index(table, tmp_path, monkeypatch, rag_search.SEMANTIC_THRESHOLD - 0.01)
    result = find("chestimaging", weak)
    assert result["status"] == "not_found" and result["candidates"] == [] and result["message"]


def test_a_strong_similarity_is_a_candidate_only(table, tmp_path, monkeypatch):
    strong = similar_index(table, tmp_path, monkeypatch, rag_search.SEMANTIC_THRESHOLD + 0.02)
    result = find("chestimaging", strong)
    assert result["status"] == "candidates" and codes(result) == ["71550"] and result["matches"] == []
    assert result["candidates"][0]["match_type"] == "semantic"
    # When an entry holds the typed words, neighbours in meaning are not added.
    assert codes(find("arthrography", strong)) == ["L0550"]


# ---- referral ----------------------------------------------------------------------------------------------------
def test_without_form17_the_referral_is_ready_and_shows_no_tariffs(table):
    referral = build_referral(note_for(), service_id="moh_01996", needs_form17=False)
    assert (referral["handoff_type"], referral["next_step"]) == (1, "referral_ready")
    assert referral["service"]["codes"] == [{"authority": "moh", "code": "01996", "verification_status": "unverified"}]
    assert referral["copay"] == {"amount": None, "currency": "ILS", "exempt": None} and referral["support"] == []
    extras = referral_extras(referral)
    assert extras["tariffs"] is None and extras["name_ar_source"] == "machine_unreviewed"


def test_with_form17_the_three_tariffs_go_with_the_secretary(table):
    referral = build_referral(note_for(), service_id="moh_01996", needs_form17=True)
    assert (referral["handoff_type"], referral["next_step"]) == (3, "secretary")
    assert referral["required_actions"] == ["توجّه إلى السكرتيرة لإصدار טופס 17"]
    tariffs = referral_extras(referral)["tariffs"]
    assert tariffs["label"] == TARIFF_LABEL_AR == "تعرفات بين المؤسسات، مش دفع المريض"
    assert (tariffs["price_A"], tariffs["price_B"], tariffs["price_C"]) == (100, 200, 300)
    assert referral["copay"]["amount"] is None and referral["patient_card"]["how_much"] == "عند السكرتيرة"


@pytest.mark.parametrize("answer", [None, 1, "yes"])
def test_form17_has_no_default(table, answer):
    with pytest.raises(ReferralInputError):
        build_referral(note_for(), service_id="moh_01996", needs_form17=answer)


def test_a_long_name_is_cut_in_the_referral_and_kept_whole_beside_it(table):
    referral = build_referral(note_for(), service_id="moh_L9999", needs_form17=True)
    assert len(referral["service"]["name"]["en"]) <= 200 and validate("referral", referral) == []
    extras = referral_extras(referral)
    assert extras["full_name"]["en"] == LONG_NAME.strip() and extras["tariffs"]["price_A"] is None


def test_a_service_the_plan_puts_under_review_stays_refused(table):
    note = note_for("MRI ברך עם חומר ניגוד")
    with pytest.raises(ServiceNotResolved):
        build_referral(note, service_id="svc_mri_knee", needs_form17=False)


# ---- the 12 curated services are unchanged -----------------------------------------------------------------------
def test_the_plan_is_still_matched_against_the_curated_services_only(table):
    assert match_plan(note_for("Thoracic MRI"))["matches"] == []
    assert [s.service_id for s in default_catalog().services] == sorted(CURATED_CODES)


@pytest.mark.parametrize("seed", SERVICES, ids=lambda s: s["service_id"])
def test_curated_services_keep_their_manual_names_and_codes(index, seed):
    for query in (seed["name_ar"], seed["name_en"], seed["name_he"]):
        before = search_services(query)
        after = find(query[:80], index) if len(query) <= 80 else find(query, index)
        assert [m["service_id"] for m in before["matches"]] == \
               [m["service_id"] for m in after["matches"] if m["service_id"].startswith("svc_")]
    chosen = select_service(seed["service_id"])
    assert chosen["name"]["ar"] == seed["name_ar"]
    assert [c["code"] for c in chosen["codes"]] == [seed["moh_code"]]
    own = [m for m in find(seed["name_ar"], index)["matches"] if m["service_id"] == seed["service_id"]]
    assert own and own[0]["name_ar"] == seed["name_ar"] and own[0]["name_ar_source"] == "team_manual"


# ---- API -----------------------------------------------------------------------------------------------------------
def test_api_search_limit_selection_and_extras(table, tmp_path):
    from fastapi.testclient import TestClient

    from api.main import create_app
    from tests.test_api import DOCTOR, approve_note, make_services, visit

    with TestClient(create_app(make_services(tmp_path))) as client:
        assert client.get("/api/services/search", params={"q": "M"}).status_code == 422
        found = client.get("/api/services/search", params={"q": "thoracic MRI"}).json()
        assert [c["service_id"] for c in found["candidates"]] == ["moh_71550"]
        assert client.get("/api/services/moh_71550").json()["name_ar_source"] == "machine_unreviewed"
        assert client.get("/api/services/moh_99999").status_code == 404
        vid = visit(client)
        approve_note(client, vid)
        refused = client.post(f"/api/visits/{vid}/referral",
                              json={"service_id": "moh_99999", "needs_form17": True, "decided_by": DOCTOR})
        assert refused.status_code != 200
        r = client.post(f"/api/visits/{vid}/referral",
                        json={"service_id": "moh_71550", "needs_form17": True, "decided_by": DOCTOR})
        assert r.status_code == 200, r.text
        encounter = client.get(f"/api/visits/{vid}").json()
        assert encounter["referral_extras"]["tariffs"]["price_C"] == 33
        assert "tariffs" not in encounter["referral"]


# ---- the real list (local data, not committed) -------------------------------------------------------------------
@pytest.mark.skipif(REAL_CSV is None, reason="services_guide/data/ is not on this machine")
class TestRealList:
    def test_rows_unique_codes_and_the_known_price_gaps(self):
        table = load_table(REAL_CSV)
        assert len(table.services) == len(table.by_code) == 2319
        gaps = {s.code for s in table.services if any(s.prices[f] is None for f in moh_catalog.PRICE_FIELDS)}
        assert gaps == {"J0582", "J0622", "J0652", "L8268", "L0552", "G0024", "G0026"}
        assert table.get("01996") and table.get("L5378")
        assert all(table.get(code) for code in CURATED_CODES.values())


@pytest.fixture(scope="module")
def real_index(tmp_path_factory):
    if REAL_CSV is None:
        pytest.skip("services_guide/data/ is not on this machine")
    if not list(moh_index.cache_dir().glob("passages-*.npz")):
        pytest.skip("no embedding cache: run python -m services_guide.moh_index")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(moh_index.SEMANTIC_ENV, "1")
        index = MohIndex(load_table(REAL_CSV), default_catalog())
        index.warm(wait=True)
    if index.state != "ready":
        pytest.skip("the embedding model is not on this machine")
    return index


class TestRealModel:
    @pytest.mark.parametrize("query,code", [
        ("رنين الركبة", "73721"), ("MRI knee", "73721"), ("ברך MRI", "73721"), ("اشعة صدر", "71020"),
        ("تنظير القولون", "L5378"), ("ECG", "93000"),
    ])
    def test_the_first_result(self, real_index, query, code):
        result = find(query, real_index)
        assert (codes(result, "matches") + codes(result))[0] == code

    def test_contrast_changes_the_answer(self, real_index):
        plain = find("MRI بدون صبغة", real_index)
        assert plain["status"] != "needs_review" and "73721" in codes(plain)
        result = find("MRI مع صبغة", real_index)
        assert result["status"] == "needs_review" and "73721" not in codes(result)
        assert "svc_mri_knee" in excluded(result)

    @pytest.mark.parametrize("query", ["zzzz", "asdfgh qwerty", "بيتزا", "مرحبا كيفك", "שלום מה נשמע",
                                       "how is the weather today", "وين السكرتيرة"])
    def test_unrelated_text_gives_nothing(self, real_index, query):
        result = find(query, real_index)
        assert result["status"] == "not_found" and result["candidates"] == [] and result["message"]
