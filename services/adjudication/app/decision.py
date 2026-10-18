"""Decision logic (BRD 10.8), bilingual applicant messages (BRD 13) and the evidence-ledger hash chain."""
from __future__ import annotations

import hashlib
import json
import re

PRECEDENCE = {"REJECT": 3, "REFER": 2, "RETURN": 1, "APPROVE": 0}
SENSITIVE_RX = re.compile(r"refund|cancel|liquidation|إلغاء|رد تأمين", re.I)


def effective_outcome(r: dict) -> str | None:
    if r["status"] == "FAIL":
        return r.get("outcome_on_fail") or "REFER"
    if r["status"] == "UNCERTAIN":
        return "REFER"
    return None


def aggregate(results: list[dict]) -> str:
    worst = "APPROVE"
    for r in results:
        o = effective_outcome(r)
        r["effective_outcome"] = o
        if o and PRECEDENCE[o] > PRECEDENCE[worst]:
            worst = o
    return worst


def decide(results: list[dict], service: dict) -> dict:
    decision = aggregate(results)
    ai_level = service.get("ai_level", "Partial")
    stp = service.get("stp_eligible", "No")
    sensitive = bool(service.get("sensitive")) or bool(SENSITIVE_RX.search(service.get("name_en", "") + " " + service.get("name_ar", "")))
    reasons = []
    if decision == "APPROVE":
        auto = stp == "Yes" and ai_level not in ("None",) and not sensitive
        if stp == "Conditional":
            reasons.append("STP is conditional for this service; recommended to the officer")
        mode = "auto" if auto else "recommended"
        task_reason = None if auto else ("sensitive_action" if sensitive else "recommended_approval")
    elif decision == "RETURN":
        auto = ai_level != "None" and not sensitive
        mode = "auto" if auto else "recommended"
        task_reason = None if auto else "recommended_return"
    elif decision == "REJECT":
        auto = bool(service.get("auto_reject_enabled")) and ai_level != "None"
        mode = "auto" if auto else "recommended"
        task_reason = None if auto else "recommended_rejection"
    else:
        mode, task_reason = "recommended", "REFER"
    if ai_level == "None":
        reasons.append("AI level None: the engine assists, the officer decides (Q-49)")
    if sensitive:
        reasons.append("sensitive action (refund / cancellation) always requires an officer (FR-017)")
    priority = {"REJECT": "high", "REFER": "medium", "APPROVE": "normal", "RETURN": "low"}[decision]
    route = service.get("review_route") or ["Reviewer"]
    queue = None
    if task_reason:
        queue = {"queue": f"{service.get('department', 'IDP')}/{route[0]}", "priority": priority, "reason": task_reason,
                 "review_route": route}
    return {"decision": decision, "decision_mode": mode, "officer_queue": queue, "notes": reasons, "priority": priority}


def fill(template: str, params: dict) -> str:
    def rep(m: re.Match) -> str:
        v = params.get(m.group(1))
        return str(v) if v not in (None, "") else m.group(0).strip("{}").replace("_", " ")

    return re.sub(r"\{([a-z_]+)\}", rep, template or "")


def build_messages(results: list[dict], error_codes: dict) -> list[dict]:
    """Applicant-facing messages for failed rules (RETURN / REJECT), deduplicated by code + document."""
    out, seen = [], set()
    for r in results:
        if r.get("effective_outcome") not in ("RETURN", "REJECT", "REFER"):
            continue
        code = r.get("error_code")
        ec = error_codes.get(code) or {}
        p = dict(r.get("params") or {})
        key = (code, r.get("doc_role"))
        en = fill(ec.get("message_en", ec.get("title", code or "")), {**p, "document": p.get("document")})
        ar = fill(ec.get("message_ar", ""), {**p, "document": p.get("document_ar") or p.get("document")})
        r["message_en"], r["message_ar"] = en, ar
        if key in seen:
            continue
        seen.add(key)
        audience = (ec.get("audience") or "Applicant").lower()
        if r["effective_outcome"] == "REFER" and "applicant" not in audience:
            continue
        out.append({"error_code": code, "message_en": en, "message_ar": ar, "doc_role": r.get("doc_role"), "rule_id": r["rule_id"],
                    "outcome": r["effective_outcome"], "audience": ec.get("audience")})
    return out


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))


def ledger_hash(prev: str, entry_type: str, payload: dict) -> str:
    return hashlib.sha256((prev + entry_type + canonical(payload)).encode()).hexdigest()
