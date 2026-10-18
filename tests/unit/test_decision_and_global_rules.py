"""Decision engine (BRD 10.8, FR-016/017) and global rules G01-G31 on synthetic analyses (TC-029..TC-031)."""
import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

from conftest import svc_import

ROOT = Path(__file__).resolve().parents[2]
_d = svc_import("adjudication", "app.decision")
_g = svc_import("adjudication", "app.global_rules")
aggregate, build_messages, decide, fill, ledger_hash = _d.aggregate, _d.build_messages, _d.decide, _d.fill, _d.ledger_hash
Att, RuleBook, attachment_rules, consistency_rules = _g.Att, _g.RuleBook, _g.attachment_rules, _g.consistency_rules


def r(status, on_fail="RETURN"):
    return {"rule_id": "X", "status": status, "outcome_on_fail": on_fail, "class": "C7"}


def test_precedence():
    assert aggregate([r("PASS"), r("NOT_APPLICABLE")]) == "APPROVE"
    assert aggregate([r("PASS"), r("FAIL", "RETURN")]) == "RETURN"
    assert aggregate([r("FAIL", "RETURN"), r("UNCERTAIN")]) == "REFER"       # UNCERTAIN always REFER
    assert aggregate([r("UNCERTAIN"), r("FAIL", "REJECT")]) == "REJECT"
    assert aggregate([r("FAIL", "REFER"), r("FAIL", "RETURN")]) == "REFER"


def test_modes():
    full = {"ai_level": "Full", "stp_eligible": "Yes", "name_en": "Engineering Drawings Copy Request", "department": "Municipality"}
    partial = {"ai_level": "Partial", "stp_eligible": "No", "name_en": "Building permit", "review_route": ["Reviewer"]}
    assert decide([r("PASS")], full)["decision_mode"] == "auto"
    d = decide([r("PASS")], partial)
    assert d["decision_mode"] == "recommended" and d["officer_queue"]["reason"] == "recommended_approval"
    rej = decide([r("FAIL", "REJECT")], full)
    assert rej["decision_mode"] == "recommended" and rej["officer_queue"]["reason"] == "recommended_rejection"  # P18 default false
    assert decide([r("FAIL", "REJECT")], {**full, "auto_reject_enabled": True})["decision_mode"] == "auto"
    assert decide([r("FAIL", "RETURN")], full)["decision_mode"] == "auto"
    assert decide([r("UNCERTAIN")], full)["officer_queue"]["reason"] == "REFER"


def test_sensitive_and_no_ai_services_always_go_to_officer():
    refund = {"ai_level": "Full", "stp_eligible": "Yes", "name_en": "Refund insurance"}
    assert decide([r("PASS")], refund)["decision_mode"] == "recommended"
    none = {"ai_level": "None", "stp_eligible": "Yes", "name_en": "Consultant classification"}
    assert decide([r("FAIL", "RETURN")], none)["decision_mode"] == "recommended"


def test_message_parameters_filled_bilingual():
    res = [{"rule_id": "G21", "status": "FAIL", "outcome_on_fail": "RETURN", "error_code": "E-C5-001", "doc_role": "MULKIYA",
            "params": {"document": "Vehicle Ownership", "document_ar": "ملكية المركبة", "expiry_date": "2026-08-01"}, "class": "C5"}]
    aggregate(res)
    codes = {"E-C5-001": {"message_en": "The document '{document}' expired on {expiry_date}.", "message_ar": "انتهت صلاحية المستند '{document}' بتاريخ {expiry_date}.",
                          "audience": "Applicant"}}
    m = build_messages(res, codes)[0]
    assert m["message_en"] == "The document 'Vehicle Ownership' expired on 2026-08-01."
    assert "ملكية المركبة" in m["message_ar"] and "2026-08-01" in m["message_ar"]
    assert fill("{a} {b}", {"a": 1}) == "1 b"


def test_ledger_hash_chain_detects_edits():
    h1 = ledger_hash("0" * 64, "decision", {"d": "APPROVE"})
    assert h1 == ledger_hash("0" * 64, "decision", {"d": "APPROVE"})
    assert h1 != ledger_hash("0" * 64, "decision", {"d": "REJECT"})


def bundle():
    seed = ROOT / "sdf" / "seed"
    g = json.loads((seed / "global_rules.json").read_text())["items"]
    params = {p["param_id"]: p["value"] for p in json.loads((seed / "parameters.json").read_text())["items"]}
    dts = {d["doc_type_id"]: d for d in json.loads((seed / "doc_types.json").read_text())["items"]}
    return {"global_rules": g, "parameters": params, "doc_types": dts, "doc_type_catalog": list(dts.values())}


def analysis(doc_type="DT-VEH-OWN", **over):
    base = {
        "file": {"format": "PDF", "size_mb": 0.2, "pages": 2, "sha256": "x"},
        "intake": {"integrity": {"ok": True}, "malware": {"clean": True}, "size_ok": True, "format_allowed": True},
        "classification": {"doc_type_id": doc_type, "confidence": 0.97},
        "quality": {"legible": True, "issues": []}, "language": {"language": "en"},
        "extraction": {"doc_type_id": doc_type, "fields": {"expiry_date": {"value": "2027-01-01", "confidence": 0.95, "mandatory": True}},
                       "mandatory_missing": [], "low_confidence": []},
        "qr": {"present": False, "decoded": False, "codes": []}, "stamp": {"present": True, "confidence": 0.9},
        "signature": {"present": True, "confidence": 0.9}, "tamper": {"score": 0.0, "signals": []},
        "verification": {"issuer": {"accepted": True, "name": "MOI"}}, "parts": {"detected": 2},
    }
    base.update(over)
    return base


def run(att, sub=dt.date(2026, 10, 15)):
    b = bundle()
    return {x["rule_id"]: x for x in attachment_rules(att, b, RuleBook(b), sub, ["PDF", "JPG", "JPEG", "PNG"])}


SLOT = {"role": "VEHICLE_OWNERSHIP", "doc_type_id": "DT-VEH-OWN", "label_en": "Vehicle Ownership", "label_ar": "ملكية المركبة"}


def test_clean_document_passes():
    res = run(Att("A1", "VEHICLE_OWNERSHIP", "m.pdf", "VEHICLE_OWNERSHIP", SLOT, analysis()))
    assert {k: v["status"] for k, v in res.items() if v["status"] in ("FAIL", "UNCERTAIN")} == {}


def test_expired_document_returns():
    a = analysis()
    a["extraction"]["fields"]["expiry_date"]["value"] = "2026-08-01"
    assert run(Att("A1", "VEHICLE_OWNERSHIP", "m.pdf", "VEHICLE_OWNERSHIP", SLOT, a))["G21"]["status"] == "FAIL"


def test_tamper_thresholds():
    res = run(Att("A1", "VEHICLE_OWNERSHIP", "m.pdf", "VEHICLE_OWNERSHIP", SLOT, analysis(tamper={"score": 0.9, "signals": ["edited"]})))
    assert res["G17"]["status"] == "FAIL" and res["G17"]["outcome_on_fail"] == "REJECT"
    grey = run(Att("A1", "VEHICLE_OWNERSHIP", "m.pdf", "VEHICLE_OWNERSHIP", SLOT, analysis(tamper={"score": 0.6, "signals": []})))
    assert grey["G17"]["status"] == "PASS" and grey["G18"]["status"] == "FAIL" and grey["G18"]["outcome_on_fail"] == "REFER"


def test_wrong_type_and_low_confidence():
    wrong = run(Att("A1", "VEHICLE_OWNERSHIP", "t.pdf", "VEHICLE_OWNERSHIP", SLOT, analysis(classification={"doc_type_id": "DT-TL", "confidence": 0.97})))
    assert wrong["G08"]["status"] == "FAIL"
    unsure = run(Att("A1", "VEHICLE_OWNERSHIP", "t.pdf", "VEHICLE_OWNERSHIP", SLOT, analysis(classification={"doc_type_id": "DT-VEH-OWN", "confidence": 0.6})))
    assert unsure["G09"]["status"] == "FAIL" and unsure["G09"]["outcome_on_fail"] == "REFER" and unsure["G08"]["status"] == "NOT_APPLICABLE"


def test_intake_failures_stop_further_checks():
    a = analysis(intake={"integrity": {"ok": False, "reason": "password-protected PDF"}, "malware": {"clean": True}, "size_ok": True})
    res = run(Att("A1", "VEHICLE_OWNERSHIP", "m.pdf", "VEHICLE_OWNERSHIP", SLOT, a))
    assert res["G04"]["status"] == "FAIL" and "G21" not in res


def test_max_age_for_non_expiring_documents():
    a = analysis("DT-SITE-PLAN")
    a["extraction"]["fields"] = {"issue_date": {"value": "2025-06-01", "confidence": 0.95, "mandatory": True}}
    slot = {"role": "SITE_PLAN", "doc_type_id": "DT-SITE-PLAN", "label_en": "Site plan"}
    res = run(Att("A2", "SITE_PLAN", "s.pdf", "SITE_PLAN", slot, a))
    assert res["G23"]["status"] == "FAIL"  # > 365 days (P07)


def test_identity_consistency():
    b = bundle()
    eid = analysis("DT-EID")
    eid["extraction"]["fields"] = {"id_number": {"value": "784-1985-1234567-1", "confidence": 0.97}, "name_en": {"value": "Mohammed Ali Al Mansoori", "confidence": 0.95}}
    att = Att("A1", "APPLICANT_EID", "e.pdf", "APPLICANT_EID", {"role": "APPLICANT_EID", "doc_type_id": "DT-EID"}, eid)
    ok = consistency_rules([att], {"applicant": {"type": "Individual", "emirates_id": "784-1985-1234567-1", "name_en": "Mohamed Ali Almansoori"}}, RuleBook(b))
    assert next(x for x in ok if x["rule_id"] == "G25")["status"] == "PASS"
    bad = consistency_rules([att], {"applicant": {"type": "Individual", "emirates_id": "784-1999-0000000-1", "name_en": "Mohammed Ali Al Mansoori"}}, RuleBook(b))
    assert next(x for x in bad if x["rule_id"] == "G25")["status"] == "FAIL"
