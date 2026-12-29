"""HTTP API tests. They use the synthetic transcriber and drafter plus the real referral service and the real
orchestrator, so every gate that is enforced here is the production one."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.deps import Services, build_services
from api.main import create_app
from api.store import EncounterStore
from core import demo_modules as dm
from core.audit_log import AuditLog
from core.orchestrator import Orchestrator, OrchestratorConfig
from services_guide.referral import build_referral

ROOT = Path(__file__).resolve().parent.parent
AUDIO = ROOT / "data" / "sample_audio"
DOCTOR = "dr_test"
SECRET = "SECRET-PATIENT-TEXT-123"
ORIGIN = "http://localhost:5173"


def make_services(tmp_path: Path, *, token: str | None = None, max_encounters: int = 50) -> Services:
    audit = AuditLog(tmp_path / "audit.db")
    orchestrator = Orchestrator(transcriber=dm.demo_transcribe, note_drafter=dm.demo_draft_note,
                                referral_service=build_referral, audit=audit,
                                config=OrchestratorConfig(audio_root=AUDIO))
    return Services(orchestrator, audit, EncounterStore(max_encounters), AUDIO, token=token, demo=True)


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(make_services(tmp_path))) as c:
        yield c


def start(client, **over):
    body = {"audio_id": "demo_visit", "consent": True, "recorded_by": DOCTOR, **over}
    return client.post("/api/visits", json=body)


def visit(client) -> str:
    r = start(client)
    assert r.status_code == 201, r.text
    return r.json()["encounter"]["encounter_id"]


def approve_note(client, vid: str) -> None:
    """Correct the low-confidence segment, draft, reject the AI suggestion, approve."""
    assert client.patch(f"/api/visits/{vid}/segments/1", json={"text": "عندي وجع بالركبة", "decided_by": DOCTOR}).status_code == 200
    assert client.post(f"/api/visits/{vid}/note/draft").status_code == 200
    r = client.post(f"/api/visits/{vid}/note/statements/2/review", json={"decision": "rejected", "decided_by": DOCTOR})
    assert r.status_code == 200, r.text
    r = client.post(f"/api/visits/{vid}/note/decision", json={"decision": "approved", "decided_by": DOCTOR})
    assert r.status_code == 200, r.text


# ---- happy path ------------------------------------------------------------------------------------------------
def test_health_and_demo_audio_list(client):
    assert client.get("/api/health").json() == {"ok": True, "demo": True, "token_required": False}
    assert client.get("/api/demo-audio").json() == [{"id": "demo_visit", "name": "demo_visit.wav"}]


def test_full_visit_through_referral_and_audit(client):
    vid = visit(client)
    assert vid.startswith("enc_")
    approve_note(client, vid)
    got = client.get(f"/api/visits/{vid}").json()
    assert got["state"] == "note_approved" and got["note"]["status"] == "approved"
    assert got["note"]["approval"]["decided_by"] == DOCTOR

    sug = client.get(f"/api/visits/{vid}/referral/suggestions").json()
    service_id = sug["items"][0]["suggestions"][0]["service_id"]
    assert sug["items"][0]["suggestions"][0]["suggested_codes"][0]["verification_status"] == "unverified"

    r = client.post(f"/api/visits/{vid}/referral", json={"service_id": service_id, "needs_form17": False, "decided_by": DOCTOR})
    assert r.status_code == 200, r.text
    enc = r.json()["encounter"]
    assert enc["state"] == "referral_ready" and enc["referral"]["doctor_approved"] is True

    events = client.get(f"/api/visits/{vid}/audit").json()["events"]
    kinds = [e["event_type"] for e in events]
    for expected in ("consent_recorded", "transcript_created", "segment_corrected", "note_drafted",
                     "suggestion_reviewed", "note_approved", "referral_created"):
        assert expected in kinds, expected
    assert client.get("/api/audit/verify").json()["ok"] is True


def test_manual_search_and_complete_without_referral(client):
    found = client.get("/api/services/search", params={"q": "MRI knee"}).json()
    assert [m["service_id"] for m in found["matches"]] == ["svc_mri_knee"]
    typed = client.get("/api/services/search", params={"q": "ركب"}).json()
    assert typed["status"] == "candidates" and typed["matches"] == []
    assert all("codes" not in c and c["matched_parts"] for c in typed["candidates"])
    by_code = client.get("/api/services/search", params={"q": "73721"}).json()
    assert [(m["service_id"], m["match_type"]) for m in by_code["matches"]] == [("svc_mri_knee", "code")]
    assert client.get("/api/services/search", params={"q": ""}).status_code == 422
    assert client.get("/api/services/search", params={"q": "m"}).status_code == 422
    assert client.get("/api/services/search", params={"q": "x" * 81}).status_code == 422
    vid = visit(client)
    approve_note(client, vid)
    r = client.post(f"/api/visits/{vid}/complete", json={"decided_by": DOCTOR})
    assert r.status_code == 200 and r.json()["encounter"]["state"] == "completed"


def test_correcting_a_segment_discards_the_draft(client):
    vid = visit(client)
    client.patch(f"/api/visits/{vid}/segments/1", json={"text": "نص", "decided_by": DOCTOR})
    assert client.post(f"/api/visits/{vid}/note/draft").status_code == 200
    r = client.patch(f"/api/visits/{vid}/segments/1", json={"text": "نص آخر", "decided_by": DOCTOR})
    assert r.json()["note_invalidated"] is True and r.json()["encounter"]["note"] is None
    assert r.json()["encounter"]["state"] == "transcribed"


# ---- gates are enforced by the server --------------------------------------------------------------------------
def test_no_consent_means_no_visit(client):
    r = start(client, consent=False)
    assert r.status_code == 400 and r.json()["reasons"] == ["consent_required"]
    assert start(client, consent="true").status_code == 422  # strict: only a real boolean


def test_unknown_or_unsafe_audio_is_refused(client):
    assert start(client, audio_id="nope").json()["reasons"] == ["invalid_audio_ref"]
    for bad in ("../secret", "..\\secret", "a/b", "demo_visit.wav", ""):
        assert start(client, audio_id=bad).status_code == 422


def test_approval_blocked_while_a_low_confidence_segment_is_uncorrected(client):
    vid = visit(client)
    client.post(f"/api/visits/{vid}/note/draft")
    r = client.post(f"/api/visits/{vid}/note/decision", json={"decision": "approved", "decided_by": DOCTOR})
    assert r.status_code == 422 and "low_confidence_uncorrected" in r.json()["reasons"]
    assert client.get(f"/api/visits/{vid}").json()["note"]["status"] == "draft"


def test_approval_blocked_while_a_suggestion_is_pending(client):
    vid = visit(client)
    client.patch(f"/api/visits/{vid}/segments/1", json={"text": "نص", "decided_by": DOCTOR})
    client.post(f"/api/visits/{vid}/note/draft")
    r = client.post(f"/api/visits/{vid}/note/decision", json={"decision": "approved", "decided_by": DOCTOR})
    assert r.status_code == 422 and r.json()["reasons"] == ["suggestions_unreviewed"]


def test_referral_needs_an_approved_note_and_suggestions_need_approval(client):
    vid = visit(client)
    client.post(f"/api/visits/{vid}/note/draft")
    body = {"service_id": "svc_mri_knee", "needs_form17": False, "decided_by": DOCTOR}
    r = client.post(f"/api/visits/{vid}/referral", json=body)
    assert r.status_code == 422 and r.json()["reasons"] == ["referral_requires_approved_note"]
    r = client.get(f"/api/visits/{vid}/referral/suggestions")
    assert r.status_code == 409 and r.json()["reasons"] == ["invalid_state:note_drafted"]


def test_steps_in_the_wrong_state_are_conflicts(client):
    vid = visit(client)
    approve_note(client, vid)
    r = client.patch(f"/api/visits/{vid}/note/statements/3", json={"text": "x", "decided_by": DOCTOR})
    assert r.status_code == 409 and r.json()["reasons"] == ["invalid_state:note_approved"]
    assert client.post(f"/api/visits/{vid}/note/draft").status_code == 409


def test_form17_answer_is_required_and_must_be_a_real_boolean(client):
    vid = visit(client)
    approve_note(client, vid)
    base = {"service_id": "svc_mri_knee", "decided_by": DOCTOR}
    assert client.post(f"/api/visits/{vid}/referral", json=base).status_code == 422
    for bad in (None, "yes", 1, 0):
        assert client.post(f"/api/visits/{vid}/referral", json={**base, "needs_form17": bad}).status_code == 422
    assert client.get(f"/api/visits/{vid}").json()["state"] == "note_approved"


def test_unknown_service_is_refused_by_the_module(client):
    vid = visit(client)
    approve_note(client, vid)
    r = client.post(f"/api/visits/{vid}/referral", json={"service_id": "svc_does_not_exist", "needs_form17": False, "decided_by": DOCTOR})
    assert r.status_code == 422 and r.json()["error"] == "step_rejected"
    assert client.get(f"/api/visits/{vid}").json()["referral"] is None


def test_a_client_cannot_set_approval_fields(client):
    vid = visit(client)
    for extra in ({"status": "approved"}, {"approval": {"decided_by": "x"}}, {"doctor_approved": True}):
        r = client.post(f"/api/visits/{vid}/note/decision", json={"decision": "approved", "decided_by": DOCTOR, **extra})
        assert r.status_code == 422 and r.json()["error"] == "invalid_request"
    r = client.post(f"/api/visits/{vid}/referral", json={"service_id": "svc_mri_knee", "needs_form17": False,
                                                          "decided_by": DOCTOR, "doctor_approved": True})
    assert r.status_code == 422


def test_bad_decisions_and_labels(client):
    vid = visit(client)
    assert client.post(f"/api/visits/{vid}/note/decision", json={"decision": "maybe", "decided_by": DOCTOR}).status_code == 422
    for label in ("two words", "a" * 65, "", "dr/../x", "د"):
        r = client.patch(f"/api/visits/{vid}/segments/1", json={"text": "x", "decided_by": label})
        assert r.status_code == 422
    assert client.patch(f"/api/visits/{vid}/segments/99", json={"text": "x", "decided_by": DOCTOR}).status_code == 404
    assert client.patch(f"/api/visits/{vid}/segments/-1", json={"text": "x", "decided_by": DOCTOR}).status_code == 422
    assert client.post(f"/api/visits/{vid}/note/draft")  # still fine afterwards


def test_unknown_and_malformed_encounter_ids(client):
    assert client.get("/api/visits/enc_0000000000000000").status_code == 404
    assert client.get("/api/visits/not%20valid!").status_code == 404
    assert client.post("/api/visits/enc_0000000000000000/note/draft").json()["error"] == "unknown_encounter"
    assert client.get("/api/visits/..%2F..%2Fx/audit").status_code == 404


def test_store_is_capped(tmp_path):
    with TestClient(create_app(make_services(tmp_path, max_encounters=1))) as c:
        assert start(c).status_code == 201
        r = start(c)
        assert r.status_code == 503 and r.json()["error"] == "too_many_encounters"


# ---- no patient text leaves in errors or the audit log --------------------------------------------------------
def test_errors_never_echo_what_the_client_sent(client):
    vid = visit(client)
    r = client.patch(f"/api/visits/{vid}/segments/1", json={"text": SECRET, "decided_by": "bad label"})
    assert r.status_code == 422 and SECRET not in r.text
    r = client.post("/api/visits", content=json.dumps({"audio_id": SECRET, "consent": True, "recorded_by": DOCTOR}),
                    headers={"Content-Type": "application/json"})
    assert SECRET not in r.text
    r = client.post("/api/visits", content="{" + SECRET, headers={"Content-Type": "application/json"})
    assert SECRET not in r.text


def test_audit_holds_hashes_not_text(client):
    vid = visit(client)
    client.patch(f"/api/visits/{vid}/segments/1", json={"text": SECRET, "decided_by": DOCTOR})
    raw = client.get(f"/api/visits/{vid}/audit").text
    assert SECRET not in raw and "text_sha256" in raw
    assert client.get(f"/api/visits/{vid}/audit", params={"limit": 0}).status_code == 422


# ---- optional shared secret and CORS ---------------------------------------------------------------------------
def test_token_is_required_when_configured(tmp_path):
    with TestClient(create_app(make_services(tmp_path, token="s3cret-token"))) as c:
        assert c.get("/api/health").json()["token_required"] is True  # health stays open
        assert c.get("/api/demo-audio").status_code == 401
        assert c.get("/api/demo-audio", headers={"X-Rafiq-Token": "wrong"}).status_code == 401
        assert c.get("/api/demo-audio", headers={"X-Rafiq-Token": "s3cret-token"}).status_code == 200
        assert c.get("/api/demo-audio", headers={"Authorization": "Bearer s3cret-token"}).status_code == 200
        assert c.get("/api/demo-audio", headers={"Authorization": "Basic s3cret-token"}).status_code == 401
        assert c.post("/api/visits", json={"audio_id": "demo_visit", "consent": True, "recorded_by": DOCTOR}).status_code == 401
        assert c.get("/api/audit/verify").status_code == 401
        assert c.get("/api/services/search", params={"q": "MRI"}).status_code == 401


def test_cors_allows_only_the_vite_origins(client):
    ok = client.options("/api/visits", headers={"Origin": ORIGIN, "Access-Control-Request-Method": "POST",
                                                "Access-Control-Request-Headers": "content-type,x-rafiq-token"})
    assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == ORIGIN
    assert "access-control-allow-credentials" not in ok.headers
    assert client.get("/api/health", headers={"Origin": "http://127.0.0.1:5173"}).headers["access-control-allow-origin"] == "http://127.0.0.1:5173"
    bad = client.options("/api/visits", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in bad.headers


def test_preflight_needs_no_token(tmp_path):
    with TestClient(create_app(make_services(tmp_path, token="t"))) as c:
        r = c.options("/api/visits", headers={"Origin": ORIGIN, "Access-Control-Request-Method": "POST"})
        assert r.status_code == 200


def test_docs_are_off_by_default(client):
    assert client.get("/docs").status_code == 404 and client.get("/openapi.json").status_code == 404


# ---- the audit log failing closed ------------------------------------------------------------------------------
def test_audit_failure_changes_nothing(tmp_path):
    services = make_services(tmp_path)
    with TestClient(create_app(services), raise_server_exceptions=False) as c:
        vid = visit(c)
        before = c.get(f"/api/visits/{vid}").json()

        def boom(*a, **k):
            from core.audit_log import AuditLogError
            raise AuditLogError("down")
        services.audit.record = boom  # type: ignore[method-assign]
        r = c.post(f"/api/visits/{vid}/note/draft")
        assert r.status_code == 503 and r.json()["error"] == "audit_unavailable"
        assert c.get(f"/api/visits/{vid}").json() == before


def test_search_by_name_in_each_language_by_code_and_by_partial_typing(client):
    def ids(q, key="matches"):
        return [m["service_id"] for m in client.get("/api/services/search", params={"q": q}).json()[key]]

    assert ids("رنين الركبة") == ["svc_mri_knee"] and ids("MRI ברך") == ["svc_mri_knee"] and ids("EEG") == ["svc_eeg"]
    assert ids("73721") == ["svc_mri_knee"] and ids("l1039") == ["svc_ct"]  # exact code, any case
    mamm = ids("mamm", "candidates")  # the curated one first, then price-list candidates (if the list is there)
    assert mamm[0] == "svc_mammography_bilat" and all(i.startswith("moh_") for i in mamm[1:])
    body = client.get("/api/services/search", params={"q": "73721"}).json()
    assert body["status"] == "found" and body["matches"][0]["codes"][0]["verification_status"] == "unverified"
    assert client.get("/api/services/search", params={"q": "737"}).json()["matches"] == []  # not a code prefix
    assert client.get("/api/services/search", params={"q": "zzzz"}).json()["status"] == "not_found"


def test_service_details_returns_codes_and_refuses_unknown_ids(client):
    r = client.get("/api/services/svc_mri_knee")
    assert r.status_code == 200 and r.json()["codes"][0]["authority"] == "MOH"
    assert client.get("/api/services/svc_nope").status_code == 404
    assert client.get("/api/services/bad%20id!").status_code == 422


def test_synthetic_mode_runs_a_visit_without_the_speech_stack(tmp_path):
    env = {"RAFIQ_API_SYNTHETIC": "1", "RAFIQ_AUDIT_DB": str(tmp_path / "audit.db"), "RAFIQ_AUDIO_ROOT": str(AUDIO)}
    services = build_services(env)
    assert services.demo is True and services.token is None
    with TestClient(create_app(services)) as c:
        vid = visit(c)
        approve_note(c, vid)
        service_id = c.get(f"/api/visits/{vid}/referral/suggestions").json()["items"][0]["suggestions"][0]["service_id"]
        r = c.post(f"/api/visits/{vid}/referral", json={"service_id": service_id, "needs_form17": True, "decided_by": DOCTOR})
        assert r.status_code == 200 and r.json()["encounter"]["referral"]["next_step"] == "secretary"
        assert r.json()["encounter"]["referral"]["required_actions"]
