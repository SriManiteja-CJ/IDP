"""End-to-end tests against the running stack (tools/run_local.sh start, or docker compose with ALLOW_PASSWORD_GRANT=true).

Maps to the BRD traceability matrix (Section 16): TC-001..TC-033.
"""
import copy
import datetime as dt
import json
import os
import time
import uuid
from pathlib import Path

import httpx
import pytest

from conftest import stack_up
from idpclient import IDPClient, check

pytestmark = [pytest.mark.e2e, pytest.mark.skipif(not stack_up(), reason="stack not running")]

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = json.loads((ROOT / "test-data" / "manifest.json").read_text()) if (ROOT / "test-data" / "manifest.json").exists() else {"cases": []}
AUTH = os.environ.get("IDP_AUTH_URL", "http://localhost:8001")
ADJ = os.environ.get("IDP_API_URL", "http://localhost:8004")
SDF = os.environ.get("IDP_SDF_URL", "http://localhost:8002")
DI = os.environ.get("IDP_DI_URL", "http://localhost:8003")
INT = os.environ.get("IDP_INT_URL", "http://localhost:8006")
RUN = uuid.uuid4().hex[:6]
DEMO_PW = os.environ.get("DEMO_PASSWORD", "Passw0rd!")
ADMIN_PW = os.environ.get("ADMIN_PASSWORD", "Admin@12345")


@pytest.fixture(scope="module")
def cl() -> IDPClient:
    return IDPClient()


def user(cl: IDPClient, name: str, pw: str = DEMO_PW) -> dict:
    return {"authorization": f"Bearer {cl.user_token(name, pw)}"}


def fresh(case_id: str, cl: IDPClient, **override) -> dict:
    c = cl.load_case(case_id)
    app = copy.deepcopy(c["application"])
    app["request_id"] = f"{app['request_id']}-{RUN}-{uuid.uuid4().hex[:4]}"
    app.update(override)
    return {**c, "application": app}


# ----------------------------------------------------------------------------- functional cases (TC-001..TC-009, TC-026..TC-031)
@pytest.mark.parametrize("case_id", [c["case_id"] for c in MANIFEST["cases"] if not c["expect"].get("idempotency_of")])
def test_case(case_id, cl):
    c = fresh(case_id, cl)
    r = cl.submit(c["application"], wait=True)
    assert r.status_code == 200, r.text[:500]
    body = r.json()
    assert check(c, body) == [], body.get("rule_results")
    assert body["sdf_version"] and body["trace_id"] and body["audit_id"]
    assert body["processing_ms"] < 10_000  # NFR-001: <= 10 s per application decision


def test_every_failed_rule_is_returned_with_code_and_bilingual_message(cl):
    """FR-015 / FR-019: all failures are returned (not only the first), with error codes and AR/EN messages."""
    c = fresh("SRV02-03", cl)
    body = cl.submit(c["application"]).json()
    failed = [r for r in body["rule_results"] if r["status"] in ("FAIL", "UNCERTAIN")]
    assert len(failed) >= 2 and all(r["error_code"] for r in failed)
    assert body["messages"] and all(m["message_en"] and m["message_ar"] for m in body["messages"])
    assert any("{" not in m["message_en"] for m in body["messages"])  # parameters filled in


# ----------------------------------------------------------------------------- integration (TC-013, TC-017)
def test_idempotent_resubmission_and_conflict(cl):
    c = fresh("SRV02-01", cl)
    a = cl.submit(c["application"]).json()
    b = cl.submit(c["application"]).json()
    assert a["application_id"] == b["application_id"]
    changed = copy.deepcopy(c["application"])
    changed["application_data"]["parking_area"] = 9
    assert cl.submit(changed).status_code == 409


def test_async_submission_and_status_polling(cl):
    c = fresh("ED01-01", cl)
    r = cl.submit(c["application"], wait=False)
    assert r.status_code == 202 and r.json()["status"] in ("received", "processing", "decided")
    rid = c["application"]["request_id"]
    for _ in range(60):
        st = cl.http.get(f"{ADJ}/v1/applications/{rid}/status", headers=cl.h()).json()
        if st["status"] in ("decided", "officer_review", "closed"):
            break
        time.sleep(0.5)
    assert st["status"] == "decided" and st["decision"] == "APPROVE" and st["final_decision"] == "APPROVE"


def test_unknown_service_and_bad_hash_rejected_at_intake(cl):
    c = fresh("SRV02-01", cl, service_id="NOPE-01")
    assert cl.submit(c["application"]).status_code == 422
    c = fresh("SRV02-01", cl)
    c["application"]["attachments"][0]["sha256"] = "0" * 64
    assert cl.submit(c["application"]).status_code == 422


def test_webhook_delivered_with_valid_signature(cl):
    c = fresh("SRV02-01", cl, callback_url=f"{INT}/v1/webhooks/digital-uaq")
    body = cl.submit(c["application"]).json()
    admin = user(cl, "admin", ADMIN_PW)
    for _ in range(40):
        evts = [e for e in cl.http.get(f"{INT}/v1/webhooks/events", headers=admin).json() if e["event"].get("application_id") == body["application_id"]]
        if any(e["event"]["event_type"] == "application.referred" for e in evts):
            break
        time.sleep(0.5)
    types = {e["event"]["event_type"] for e in evts}
    assert {"application.received", "application.referred"} <= types
    assert all(e["signature_valid"] for e in evts)


# ----------------------------------------------------------------------------- security (TC-018, TC-019)
def test_oauth_client_credentials_and_scopes(cl):
    assert httpx.post(f"{AUTH}/oauth2/token", data={"grant_type": "client_credentials"}, auth=("digital-uaq-portal", "wrong")).status_code == 401
    assert httpx.post(f"{ADJ}/v1/applications", json={}).status_code == 401
    tok = httpx.post(f"{AUTH}/oauth2/token", data={"grant_type": "client_credentials"},
                     auth=("svc-docintel", os.environ.get("INTERNAL_CLIENT_SECRET", "internal-secret-change-me"))).json()["access_token"]
    c = fresh("SRV02-01", cl)
    r = httpx.post(f"{ADJ}/v1/applications", json=c["application"], headers={"authorization": f"Bearer {tok}"})
    assert r.status_code == 403 and "scope" in r.text
    jwks = httpx.get(f"{AUTH}/.well-known/jwks.json").json()
    assert jwks["keys"][0]["alg"] == "RS256"


def test_rbac_reviewer_read_only(cl):
    h = user(cl, "reviewer")
    assert httpx.get(f"{ADJ}/v1/applications", headers=h).status_code == 200
    rel = httpx.get(f"{SDF}/v1/releases", headers=h).json()[0]["version"]
    assert httpx.put(f"{SDF}/v1/releases/{rel}/service/SRV_02", json={}, headers=h).status_code == 403
    assert httpx.get(f"{AUTH}/v1/users", headers=h).status_code == 403


def test_pkce_authorization_code_flow():
    import base64
    import hashlib
    import re

    verifier = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = {"response_type": "code", "client_id": "idp-dashboard", "redirect_uri": "http://localhost:5173/callback", "state": "s1",
         "code_challenge": challenge, "code_challenge_method": "S256", "scope": "openid"}
    assert httpx.get(f"{AUTH}/oauth2/authorize", params=q).status_code == 200
    bad = httpx.post(f"{AUTH}/oauth2/authorize", data={**q, "username": "admin", "password": "nope", "provider": "local"})
    assert bad.status_code == 401
    ok = httpx.post(f"{AUTH}/oauth2/authorize", data={**q, "username": "admin", "password": ADMIN_PW, "provider": "local"})
    assert ok.status_code == 302
    code = re.search(r"code=([^&]+)", ok.headers["location"]).group(1)
    tok = httpx.post(f"{AUTH}/oauth2/token", data={"grant_type": "authorization_code", "code": code, "client_id": "idp-dashboard",
                                                  "redirect_uri": q["redirect_uri"], "code_verifier": "wrong" * 10})
    assert tok.status_code == 400  # PKCE mismatch (code is now spent)


# ----------------------------------------------------------------------------- HITL (TC-022, TC-032)
def test_officer_confirm_override_and_scope(cl):
    c = fresh("SRV02-01", cl)  # recommended approval -> officer queue
    body = cl.submit(c["application"]).json()
    app_id = body["application_id"]
    assert body["status"] == "officer_review" and body["officer_queue"]
    mun, ded = user(cl, "approver.mun"), user(cl, "approver.ded")
    q = httpx.get(f"{ADJ}/v1/officer/queue", headers=mun).json()
    assert any(t["application_id"] == app_id for t in q)
    url = f"{ADJ}/v1/applications/{app_id}/officer-decision"
    assert httpx.post(url, json={"action": "confirm"}, headers=ded).status_code == 403          # not assigned to SRV_02
    assert httpx.post(url, json={"action": "override", "decision": "REJECT", "reason": "no"}, headers=mun).status_code == 422  # reason too short
    r = httpx.post(url, json={"action": "override", "decision": "RETURN", "reason": "Plate photo unclear; please re-upload the Mulkiya"}, headers=mun)
    assert r.status_code == 200 and r.json()["final_decision"]["decision"] == "RETURN" and r.json()["status"] == "closed"
    assert httpx.post(url, json={"action": "confirm"}, headers=mun).status_code == 409          # already closed
    led = httpx.get(f"{ADJ}/v1/applications/{app_id}/ledger", headers=mun).json()
    assert led["verification"]["valid"] and led["entries"][-1]["entry_type"] == "officer_decision"


# ----------------------------------------------------------------------------- SDF versioning without code change (TC-008)
def test_sdf_new_version_takes_effect_without_redeploy(cl):
    admin = user(cl, "admin", ADMIN_PW)
    current = httpx.get(f"{SDF}/v1/releases/current", headers=admin).json()["version"]
    new = f"9.{RUN}"
    assert httpx.post(f"{SDF}/v1/releases", json={"from_version": current, "version": new}, headers=admin).status_code == 201
    svc = httpx.get(f"{SDF}/v1/releases/{new}/service/SRV_02", headers=admin).json()
    for r in svc["rules"]:
        if r["rule_id"] == "SRV_02-R01":
            r["expression"] = "doc('VEHICLE_OWNERSHIP').vehicle_type IN ['trailer']"
    saved = httpx.put(f"{SDF}/v1/releases/{new}/service/SRV_02", json=svc, headers=admin)
    assert saved.status_code == 200, saved.text
    assert httpx.post(f"{SDF}/v1/releases/{new}/status", json={"status": "approved",
                      "effective_from": (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1)).isoformat()}, headers=admin).status_code == 200
    try:
        now = dt.datetime.now(dt.timezone(dt.timedelta(hours=4))).isoformat()
        c = fresh("SRV02-01", cl, submission_date=now)
        body = cl.submit(c["application"]).json()
        assert body["sdf_version"] == new and body["decision"] == "REJECT"
        rr = next(r for r in body["rule_results"] if r["rule_id"] == "SRV_02-R01")
        assert rr["rule_version"] == 2
        pinned = fresh("SRV02-01", cl, submission_date=now, sdf_version=current)
        assert cl.submit(pinned["application"]).json()["sdf_version"] == current  # reproducibility: pinned version
    finally:
        httpx.post(f"{SDF}/v1/releases/{new}/status", json={"status": "retired"}, headers=admin)


# ----------------------------------------------------------------------------- traceability & audit (TC-016, TC-021, TC-025)
def test_complete_traceability_for_an_application(cl):
    c = fresh("BD01-01", cl)
    body = cl.submit(c["application"]).json()
    time.sleep(1.5)  # span writer flush
    tr = cl.http.get(f"{ADJ}/v1/applications/{body['application_id']}/trace", headers=user(cl, "reviewer")).json()
    services = {s["service"] for s in tr["spans"]}
    assert {"adjudication", "document-intelligence"} <= services
    kinds = {s["kind"] for s in tr["spans"]}
    assert {"graph", "agent", "tool"} <= kinds
    agents = {s["attributes"].get("node_id") for s in tr["spans"] if s["kind"] == "agent"}
    assert {"load_sdf", "analyze_documents", "completeness", "service_rules", "decide", "classify", "extract"} <= agents
    assert tr["graphs"]["adjudication"]["nodes"] and tr["graphs"]["document_intelligence"]["nodes"]
    det = cl.http.get(f"{ADJ}/v1/applications/{body['application_id']}", headers=user(cl, "reviewer")).json()
    assert det["ledger"]["valid"] and det["ledger"]["entries"] >= 4
    mv = det["application"]["model_versions"]
    assert mv["sdf_release"] and mv["rule_versions"] and mv["docintel"]  # FR-031: SDF, rule and model versions recorded


def test_audit_chain_intact(cl):
    v = cl.http.get(f"{ADJ}/v1/audit/verify", headers=user(cl, "admin", ADMIN_PW)).json()
    assert v["valid"] and v["checked"] > 0


def test_document_intelligence_standalone(cl):
    files = {"file": ("trade_license.pdf", (ROOT / "test-data" / "standalone" / "trade_license.pdf").read_bytes(), "application/pdf")}
    r = httpx.post(f"{DI}/v1/analyze/upload", files=files, headers=user(cl, "sdf.author"), timeout=120)
    assert r.status_code == 200
    a = r.json()
    assert a["classification"]["doc_type_id"] == "DT-TL" and a["qr"]["decoded"]
    assert a["verification"]["digital_uaq"]["found"] and a["extraction"]["fields"]["license_no"]["value"] == "UAQ-TL-100245"
    assert a["processing_ms"] < 2500  # NFR-001 per document (CPU path)


def test_analytics_endpoints(cl):
    h = user(cl, "reviewer")
    o = cl.http.get(f"{ADJ}/v1/analytics/overview", headers=h).json()
    assert o["applications"] > 0 and o["stp_rate"] is not None
    for p in ("timeseries", "services", "compliance", "reason-codes", "agents", "officers", "documents", "llm"):
        assert cl.http.get(f"{ADJ}/v1/analytics/{p}", headers=h).status_code == 200


def test_rule_compiler_agent_proposes_valid_expression(cl):
    r = httpx.post(f"{SDF}/v1/rule-compiler", json={"service_id": "BD01", "rule_id": "BD01-R02"}, headers=user(cl, "sdf.author"), timeout=60)
    assert r.status_code == 200 and r.json()["validation"]["valid"] and "L03" in r.json()["expression"]
