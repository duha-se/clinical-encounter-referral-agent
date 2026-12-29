"""Price-list candidates for the doctor's plan: shape, safety, selection, and the evaluation cases that pass.

Synthetic-list tests run anywhere (word search only). ``TestEvaluation`` needs the local price list, the
embedding model and its cache, and skips otherwise.
"""
from __future__ import annotations

import copy

import pytest

from services_guide import evaluate, moh_catalog, moh_index, plan_search
from services_guide.guardrails import check_selection, check_suggestions
from services_guide.referral import ReferralInputError, ServiceNotResolved, build_referral
from services_guide.referral_agent import select_referral, suggest_referrals
from services_guide.search_tool import default_catalog
from tests.test_rag_codes import REAL_CSV, write_csv
from tests.test_services_guide import approved_note

ROWS = [
    ("43235", "אנדוסקופיה של דרכי עיכול עליונות", "UGI endoscopy, with/without sampling", "تنظير علوي", 1, 2, 3),
    ("92557", "בדיקת שמיעה מקיפה", "Auditory test, comprehensive", "فحص سمع شامل", 1, 2, 3),
    ("71020", "צילום בית החזה", "Chest radiologic examination, up to two views", "صورة أشعة للصدر", 1, 2, 3),
    ("L0160", "צילום בית החזה נוסף", "Chest radiologic examination, third or more additional views",
     "صورة إضافية للصدر", 1, 2, 3),
    ("L0550", "MRI עם חומר ניגוד", "MRI arthrography, with contrast material", "رنين بمادة ظليلة", 1, 2, 3),
    ("71550", "MRI בית החזה", "Thoracic MRI, without contrast material", "رنين للصدر، بدون مادة تباين", 1, 2, 3),
    ("93000", "ECG", "ECG (Electrocardiogram)", "تخطيط كهربية القلب", 1, 2, 3),
    ("L9490", "מעקב", "Follow up service, free of charge", "متابعة", 0, 0, 0),
] + [(f"9000{n}", f"בדיקה {n}", f"Zeta panel number {n}", f"فحص زيتا {n}", 1, 2, 3) for n in range(8)]


@pytest.fixture(autouse=True)
def table(tmp_path, monkeypatch):
    monkeypatch.setenv(moh_catalog.CSV_ENV, str(write_csv(tmp_path / "list.csv", ROWS)))
    return moh_catalog.default_table()


def note(*texts):
    return approved_note([("doctor_statement", t) for t in texts])


def items(*texts):
    return suggest_referrals(note(*texts))["items"]


def offered(text):
    return [s["code"] for s in items(text)[0]["suggestions"]]


def reviewed(text):
    return [r["service_id"] for r in items(text)[0]["needs_review"]]


@pytest.mark.parametrize("text,code", [("Refer for gastroscopy", "43235"), ("تنظير معدة", "43235"),
                                       ("להפנות לגסטרוסקופיה", "43235"), ("audiogram", "92557"),
                                       ("chest X-ray", "71020"), ("صورة أشعة للصدر", "71020")])
def test_the_doctors_words_reach_the_list(text, code):
    assert offered(text)[0] == code


def test_a_candidate_carries_everything_the_screen_needs():
    candidate = items("gastroscopy")[0]["suggestions"][0]
    assert candidate["candidate"] is True and candidate["service_id"] == "moh_43235"
    assert {"code", "name_ar", "name_en", "name_he", "score", "name_ar_source", "reason"} <= set(candidate)
    assert candidate["name_ar_source"] == "machine_unreviewed" and "gastroscopy" in candidate["reason"]
    assert 0 < candidate["score"] < 0.8 and candidate["suggested_codes"][0]["code"] == "43235"


def test_several_requests_in_one_statement():
    assert offered("ECG, chest X-ray and audiogram") == ["93000", "71020", "92557"]
    assert offered("بدنا تنظير معدة وفحص سمع") == ["43235", "92557"]


def test_the_curated_service_stays_first_under_its_manual_name():
    first = items("ECG and gastroscopy")[0]["suggestions"][0]
    assert (first["service_id"], first["candidate"], first["name_ar_source"]) == ("svc_ecg", False, "team_manual")
    assert first["name"] == dict(next(s for s in default_catalog().services if s.service_id == "svc_ecg").name)


def test_at_most_five_candidates_per_statement():
    assert len(offered("zeta panel")) == plan_search.load_config()["max_candidates"] == 5


@pytest.mark.parametrize("text", ["follow up in two weeks", "drink fluids and rest", "خذ باراسيتامول عند اللزوم",
                                  "להמשיך בטיפול", "No need for gastroscopy", "ما في داعي لصورة أشعة للصدر",
                                  "לא צריך בדיקת שמיעה", "بلاش تنظير المعدة", "gastroscopy not needed"])
def test_nothing_to_refer_gives_an_empty_list(text):
    assert offered(text) == []


def test_contrast_is_not_weakened():
    assert "71550" not in offered("thoracic MRI with contrast") and "moh_71550" in reviewed("thoracic MRI with contrast")
    assert offered("thoracic MRI without contrast") == ["71550"]
    assert reviewed("MRI knee with contrast") == ["svc_mri_knee"] and "73721" not in offered("MRI knee with contrast")


def test_the_add_on_codes_are_not_suggested():
    assert "L0160" not in offered("chest X-ray") and "L9490" not in offered("follow up service")


# ---- guardrail and selection -----------------------------------------------------------------------------------
def test_suggestions_and_the_doctors_pick_pass_the_guardrail():
    plan = note("gastroscopy")
    suggestions = suggest_referrals(plan)
    assert check_suggestions(plan, suggestions) == []
    selection = select_referral(plan, 10, "moh_43235")
    assert selection["confirmed"] is False and check_selection(selection, plan) == []


def test_an_invented_or_swapped_code_is_caught():
    plan = note("gastroscopy")
    suggestions = copy.deepcopy(suggest_referrals(plan))
    suggestions["items"][0]["suggestions"][0]["suggested_codes"][0]["code"] = "99999"
    assert "code_not_in_catalog" in check_suggestions(plan, suggestions)
    with pytest.raises(ReferralInputError):
        build_referral(plan, service_id="moh_99999", needs_form17=False)


def test_a_candidate_is_never_chosen_for_the_doctor():
    with pytest.raises(ServiceNotResolved):
        build_referral(note("gastroscopy"), needs_form17=False)
    with pytest.raises(ServiceNotResolved):
        build_referral(note("ECG and gastroscopy"), needs_form17=False)
    assert build_referral(note("gastroscopy"), service_id="moh_43235", needs_form17=False)["handoff_type"] == 1


# ---- the evaluation cases, on the real list and model ----------------------------------------------------------
# Cases that are not fully right today (a missed code or an extra one). Remove an id when it is fixed.
KNOWN_IMPERFECT = {"o06", "f02", "f03", "f04", "f11", "f13", "f16", "f18"}
SCORED = [c for c in evaluate.load_cases() if not c.get("needs_human_check")]


@pytest.fixture(scope="class")
def real():
    if REAL_CSV is None or not list(moh_index.cache_dir().glob("passages-*.npz")):
        pytest.skip("needs the local price list and python -m services_guide.moh_index")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(moh_index.SEMANTIC_ENV, "1")
        patch.delenv(moh_catalog.CSV_ENV, raising=False)
        moh_index._instances.clear()
        index = moh_index.default_index()
        index.warm(wait=True)
        if index.state != "ready":
            pytest.skip("the embedding model is not on this machine")
        results = {c["id"]: evaluate.shown_codes(c["plan"]) for c in SCORED}
    moh_index._instances.clear()
    return results


class TestEvaluation:
    @pytest.fixture(autouse=True)
    def table(self):
        """The real list here, not the synthetic one."""

    @pytest.mark.parametrize("case", [c for c in SCORED if c["id"] not in KNOWN_IMPERFECT], ids=lambda c: c["id"])
    def test_a_case_that_passes_keeps_passing(self, real, case):
        codes = real[case["id"]]
        assert set(case["expected"]) <= set(codes)
        assert set(codes) <= set(case["expected"]) | set(case["also_ok"])
        assert bool(codes[:1]) == bool(case["expected"])

    @pytest.mark.parametrize("case", [c for c in SCORED if not c["expected"]], ids=lambda c: c["id"])
    def test_no_suitable_service_stays_empty(self, real, case):
        assert set(real[case["id"]]) <= set(case["also_ok"])


@pytest.mark.parametrize("opening", ["Clinician requests a ", "הרופא מבקש "])
def test_the_opening_of_the_note_agents_orders_does_not_hide_the_price_list(opening):
    index = moh_index.default_index()
    found, _ = plan_search.candidates_for(opening + "gastroscopy", default_catalog(), index)
    assert found and found == plan_search.candidates_for("gastroscopy", default_catalog(), index)[0]
