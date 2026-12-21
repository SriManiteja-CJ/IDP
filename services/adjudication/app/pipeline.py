"""Adjudication agents and the per-application agent graph (BRD 10.7 processing pipeline).

    load_sdf -> validate_application -> analyze_documents -> completeness(C1) ----\
                                                         -> document_checks(C0,C2-C5) -> service_rules(C6/C7) -> decide -> route_hitl -> persist -> notify
                                                         -> consistency(C6) ------/
                                                         -> fines(G31) ----------/
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re

from idp_common.agents import Agent, AgentContext, AgentGraph, AgentResult, Node, register_agent
from idp_common.dsl import EvalContext, evaluate_rule
from idp_common.dsl.evaluator import DocFile, DocView, FieldVal, RegisterUnavailable
from idp_common.http import ServiceError
from idp_common.llm import LLMUnavailable
from idp_common.validators import parse_date, parse_number

from .decision import build_messages, decide, effective_outcome
from .global_rules import Att, RuleBook, attachment_rules, consistency_rules

log = logging.getLogger("adjudication.pipeline")

TYPE_CHECKS = {
    "number": lambda v: parse_number(v) is not None,
    "date": lambda v: parse_date(v) is not None,
    "boolean": lambda v: str(v).lower() in ("true", "false", "y", "n", "yes", "no", "1", "0") or isinstance(v, bool),
}


def S(ctx: AgentContext) -> dict:
    return ctx.state


def submission_date(ctx: AgentContext) -> dt.date:
    sd = S(ctx)["payload"]["submission_date"]
    if isinstance(sd, str):
        sd = dt.datetime.fromisoformat(sd.replace("Z", "+00:00"))
    # GST (UTC+4) reference date for validity rules
    return (sd.astimezone(dt.timezone(dt.timedelta(hours=4)))).date() if sd.tzinfo else sd.date()


@register_agent
class LoadSDFAgent(Agent):
    name = "load_sdf"
    title = "Service definition"
    description = "Resolves the SDF release effective on the submission date (or the pinned sdf_version) for the service."

    async def run(self, ctx: AgentContext) -> AgentResult:
        p = S(ctx)["payload"]
        params = {"service_id": p["service_id"], "at": p["submission_date"] if isinstance(p["submission_date"], str) else p["submission_date"].isoformat()}
        if p.get("sdf_version"):
            params["version"] = p["sdf_version"]
        try:
            bundle = await ctx.tool("sdf.resolve", lambda: ctx.svc("sdf").get("/v1/resolve", params=params), input=params)
        except ServiceError as e:
            S(ctx)["fatal"] = f"SDF resolution failed: {e.status} {e.body[:200]}"
            return AgentResult("error", S(ctx)["fatal"])
        S(ctx)["bundle"] = bundle
        S(ctx)["rulebook"] = RuleBook(bundle)
        svc = bundle["service"]
        slots = {d["role"]: d for d in svc["documents"]}
        for a in S(ctx)["atts"]:
            a.slot = slots.get(a.slot_role)
        return AgentResult("ok", f"{svc['service_id']} v{svc['version']} from SDF {bundle['release']['version']}",
                           {"sdf_version": bundle["release"]["version"], "rules": len(svc["rules"]), "documents": len(svc["documents"])})


@register_agent
class ValidateApplicationAgent(Agent):
    name = "validate_application"
    title = "Application validation"
    description = "Checks applicant eligibility for the service and mandatory, correctly typed application data (G32, G33)."
    check_class = "C1"

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = S(ctx)
        b, p = st["bundle"], st["payload"]
        svc = b["service"]
        rb: RuleBook = st["rulebook"]
        data = p.get("application_data") or {}
        missing, bad = [], []
        for f in svc.get("application_data", []):
            v = data.get(f["key"])
            if f.get("mandatory") and v in (None, "", []):
                missing.append(f["key"])
            elif v not in (None, "") and f.get("type") in TYPE_CHECKS and not TYPE_CHECKS[f["type"]](v):
                bad.append(f"{f['key']} ({f['type']})")
        res = []
        if "G32" in rb.defs:
            res.append(rb.r("G32", "FAIL" if missing or bad else "PASS", doc_role="APPLICATION", conf=1.0,
                            reason=("missing: " + ", ".join(missing) if missing else "") + (" invalid: " + ", ".join(bad) if bad else "") or None,
                            evidence=[{"source": "application", "field": k, "value": None} for k in missing],
                            params={"document": ", ".join(missing + bad), "fields": ", ".join(missing + bad)}))
        st["missing_app_fields"] = set(missing)
        at = p["applicant"]["type"]
        allowed = svc.get("applicant_types", "")
        eligible = (not allowed) or at.lower() in allowed.lower() or "heirs" in allowed.lower() or "owners" in allowed.lower() \
            or "landlord" in allowed.lower()
        if "G33" in rb.defs:
            res.append(rb.r("G33", "PASS" if eligible else "FAIL", doc_role="APPLICATION", conf=1.0,
                            reason=None if eligible else f"service is for {allowed}", params={"reason": f"service is for {allowed}"}))
        st["results"].extend(res)
        return AgentResult("ok" if not (missing or bad) and eligible else "warning",
                           f"{len(svc.get('application_data', []))} fields checked; missing {len(missing)}, invalid {len(bad)}; applicant {at} "
                           f"{'eligible' if eligible else 'not eligible'}")


@register_agent
class DocumentAnalysisAgent(Agent):
    name = "analyze_documents"
    title = "Document intelligence (per attachment)"
    description = "Sends every attachment to the document-intelligence service (classification, OCR, extraction, authenticity) in parallel."

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = S(ctx)
        svc = st["bundle"]["service"]
        slots = {d["role"]: d for d in svc["documents"]}
        params = {k: st["bundle"]["parameters"].get(k) for k in ("P01", "P02", "P13", "P14", "P15", "P16", "P17")}
        allowed = svc.get("allowed_formats") or params["P14"]
        sem = asyncio.Semaphore(1)
        atts: list[Att] = st["atts"]

        async def one(a: Att) -> None:
            slot = slots.get(a.slot_role)
            body = {"attachment_id": a.attachment_id, "application_id": st["application_id"], "slot_role": a.slot_role,
                    "file_name": a.file_name, "mime_type": st["att_rows"][a.attachment_id]["mime_type"],
                    "storage_uri": st["att_rows"][a.attachment_id]["storage_uri"],
                    "expected_doc_type": slot["doc_type_id"] if slot else None,
                    "accepted_doc_types": (slot or {}).get("accepted_doc_types") or [],
                    "extra_fields": (slot or {}).get("fields_used") or [], "allowed_formats": allowed, "params": params}
            async with sem:
                try:
                    a.analysis = await ctx.svc("docintel").post("/v1/analyze", json=body)
                    a.status = a.analysis.get("status", "done")
                except ServiceError as e:
                    a.analysis, a.status = {}, "error"
                    log.warning("docintel failed for %s: %s", a.attachment_id, e)

        await asyncio.gather(*(one(a) for a in atts))
        failed = [a.attachment_id for a in atts if a.status == "error"]
        ms = sum(float(a.analysis.get("processing_ms") or 0) for a in atts)
        return AgentResult("ok" if not failed else "warning",
                           f"{len(atts)} attachment(s) analysed" + (f"; failed: {failed}" if failed else ""),
                           {"attachments": len(atts), "failed": len(failed), "di_ms_total": round(ms, 1)})


@register_agent
class CompletenessAgent(Agent):
    name = "completeness"
    title = "Completeness & slot mapping"
    description = "Re-maps mis-slotted documents, then checks mandatory, conditional and alternative documents and multi-part completeness (G05-G07)."
    check_class = "C1"

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = S(ctx)
        b = st["bundle"]
        svc = b["service"]
        rb: RuleBook = st["rulebook"]
        atts: list[Att] = st["atts"]
        P = b["parameters"]
        slots = {d["role"]: d for d in svc["documents"]}
        accepted = {r: set([d["doc_type_id"]] + list(d.get("accepted_doc_types") or [])) for r, d in slots.items()}
        # G08 re-mapping: a confidently classified document that belongs to another slot is moved there when that
        # slot is empty or its occupant is itself mis-slotted (swapped uploads); every change is logged
        thr = P.get("P01", 0.85)

        def detected(a: Att) -> str | None:
            cls = (a.analysis or {}).get("classification") or {}
            return cls.get("doc_type_id") if float(cls.get("confidence") or 0) >= thr else None

        def fits(a: Att, role: str) -> bool:
            return detected(a) in accepted.get(role, set())

        remaps = []
        for _ in range(2):
            for a in atts:
                det = detected(a)
                if not det or fits(a, a.effective_role):
                    continue
                occupants = {x.effective_role: x for x in atts if x is not a}
                target = next((r for r, types in accepted.items() if det in types and
                               (r not in occupants or not fits(occupants[r], r))), None)
                if not target:
                    continue
                other = occupants.get(target)
                old = a.effective_role
                a.remapped_from = a.remapped_from or a.slot_role
                a.effective_role, a.slot = target, slots[target]
                remaps.append(f"{a.attachment_id}: {old} -> {target}")
                if other is not None and old in slots and fits(other, old):
                    other.remapped_from = other.remapped_from or other.slot_role
                    other.effective_role, other.slot = old, slots[old]
                    remaps.append(f"{other.attachment_id}: {target} -> {old}")
        st["remaps"] = remaps
        for a in atts:
            a.mismatched = bool(detected(a)) and a.effective_role in slots and not fits(a, a.effective_role)
        by_role: dict[str, list[Att]] = {}
        for a in atts:
            by_role.setdefault(a.effective_role, []).append(a)
        res = []
        evctx = build_eval_context(st, submission_date(ctx))
        alt_groups: dict[str, list[dict]] = {}
        for d in svc["documents"]:
            if d.get("requirement") == "A":
                alt_groups.setdefault(d.get("alternative_group") or d["role"], []).append(d)
        for d in svc["documents"]:
            role, req = d["role"], d.get("requirement", "M")
            present = bool(by_role.get(role))
            if req == "M":
                res.append(rb.r("G05", "PASS" if present else "FAIL", doc_role=role, conf=1.0,
                                params={"document": d.get("label_en") or role, "document_ar": d.get("label_ar") or role}))
            elif req == "C":
                cond_status, cond_conf, why = await evaluate_condition(ctx, d, evctx)
                if cond_status is False:
                    res.append(rb.r("G06", "NOT_APPLICABLE", doc_role=role, reason=f"condition false: {d.get('condition') or d.get('condition_text')}"))
                elif present:
                    res.append(rb.r("G06", "PASS", doc_role=role, conf=1.0))
                elif cond_status is True:
                    res.append(rb.r("G06", "FAIL", doc_role=role, conf=cond_conf, reason=why,
                                    params={"document": d.get("label_en") or role, "document_ar": d.get("label_ar") or role,
                                            "condition": d.get("condition_text") or d.get("condition")}))
                else:
                    res.append(rb.r("G06", "UNCERTAIN", doc_role=role, conf=cond_conf, reason=f"condition could not be evaluated: {why}",
                                    params={"document": d.get("label_en") or role, "condition": d.get("condition_text")}))
        for g, members in alt_groups.items():
            present = [m["role"] for m in members if by_role.get(m["role"])]
            res.append(rb.r("G05", "PASS" if present else "FAIL", doc_role=" | ".join(m["role"] for m in members), conf=1.0,
                            reason=f"alternatives: {[m['role'] for m in members]}",
                            params={"document": " / ".join(m.get("label_en") or m["role"] for m in members),
                                    "document_ar": " / ".join(m.get("label_ar") or m["role"] for m in members)}))
        # G07 multi-part completeness (both sides of ID cards, all pages)
        for role, files in by_role.items():
            files = [f for f in files if f.usable]
            if not files:
                continue
            dtype = b["doc_types"].get(files[0].doc_type_id or "") or b["doc_types"].get((files[0].slot or {}).get("doc_type_id")) or {}
            expected = int(dtype.get("parts") or 1)
            if expected == 2:
                detected = sum(int((a.analysis.get("parts") or {}).get("detected") or 1) for a in files)
                res.append(rb.r("G07", "PASS" if detected >= 2 else "FAIL", att=files[0], conf=0.95,
                                reason=f"{detected} of 2 sides found"))
            else:
                res.append(rb.r("G07", "NOT_APPLICABLE", att=files[0]))
        unexpected = [a for a in atts if a.slot is None]
        st["results"].extend(res)
        fails = [r for r in res if r["status"] in ("FAIL", "UNCERTAIN")]
        return AgentResult("ok" if not fails else "warning",
                           f"{len(svc['documents'])} slot(s); {len(fails)} issue(s); {len(remaps)} re-mapped; {len(unexpected)} unexpected",
                           {"remaps": remaps})


async def evaluate_condition(ctx: AgentContext, slot: dict, evctx: EvalContext) -> tuple[bool | None, float, str]:
    if slot.get("condition"):
        out = await evaluate_rule(slot["condition"], evctx, threshold=0.0)
        if out.status == "PASS":
            return True, out.confidence, slot["condition"]
        if out.status == "FAIL":
            return False, out.confidence, slot["condition"]
        if out.status == "NOT_APPLICABLE":
            return False, 1.0, slot["condition"]
        return None, out.confidence, out.reason or "unknown"
    text = slot.get("condition_text") or ""
    if not text:
        return True, 1.0, "conditional (no condition stated)"
    j = await llm_judge(ctx, "condition_judge", f"Is this document required for this application? Condition: {text}", {}, evctx)
    return j.get("result"), float(j.get("confidence") or 0), j.get("reason") or text


@register_agent
class DocumentChecksAgent(Agent):
    name = "document_checks"
    title = "Document checks (intake, classification, quality, authenticity, validity)"
    description = "Applies global rules G01-G04, G08-G24 and G30 to every attachment, plus the cross-application reuse check G20."
    check_class = "C4"

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = S(ctx)
        b = st["bundle"]
        rb: RuleBook = st["rulebook"]
        sd = submission_date(ctx)
        allowed = b["service"].get("allowed_formats") or b["parameters"].get("P14") or []
        res = []
        for a in st["atts"]:
            res.extend(attachment_rules(a, b, rb, sd, allowed))
            res.append(await reuse_check(ctx, a, rb))
        st["results"].extend(res)
        fails = [r for r in res if r["status"] in ("FAIL", "UNCERTAIN")]
        return AgentResult("ok" if not fails else "warning", f"{len(res)} checks on {len(st['atts'])} attachment(s); {len(fails)} issue(s)",
                           {"checks": len(res), "issues": len(fails)})


async def reuse_check(ctx: AgentContext, a: Att, rb: RuleBook) -> dict:
    st = S(ctx)
    db = st["db"]
    sha = (a.analysis.get("file") or {}).get("sha256")
    number = (a.analysis.get("verification") or {}).get("document_number")
    applicant = st["payload"]["applicant"]
    me = applicant.get("emirates_id") or applicant.get("trade_license_no") or applicant.get("passport_no") or ""
    rows = await db.fetch_all(
        """SELECT ap.request_id, ap.applicant->>'emirates_id' AS eid, ap.applicant->>'trade_license_no' AS tl,
                  ap.applicant->>'passport_no' AS pp
           FROM attachments t JOIN applications ap ON ap.id = t.application_id
           WHERE ap.id <> :me AND ap.status NOT IN ('closed','failed') AND (t.sha256 = :sha OR (:num <> '' AND t.document_number = :num))
           LIMIT 20""", {"me": st["application_id"], "sha": sha or "-", "num": str(number or "")})
    others = [r for r in rows if (r["eid"] or r["tl"] or r["pp"] or "") != me]
    if others:
        return rb.r("G20", "FAIL", att=a, conf=0.95, reason=f"used in {[r['request_id'] for r in others][:3]}",
                    evidence=[{"doc_role": a.effective_role, "field": "@sha256", "value": sha}, {"source": "applications", "value": [r["request_id"] for r in others][:3]}])
    return rb.r("G20", "PASS", att=a, conf=1.0)


@register_agent
class ConsistencyAgent(Agent):
    name = "consistency"
    title = "Cross-document consistency"
    description = "Applicant identity, establishment, plot and reference numbers across documents and the application (G25-G29)."
    check_class = "C6"

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = S(ctx)
        res = consistency_rules(st["atts"], st["payload"], st["rulebook"])
        st["results"].extend(res)
        fails = [r for r in res if r["status"] in ("FAIL", "UNCERTAIN")]
        return AgentResult("ok" if not fails else "warning", f"{len(res)} consistency checks; {len(fails)} issue(s)")


@register_agent
class FinesAgent(Agent):
    name = "fines"
    title = "Fines clearance"
    description = "Where the service requires it, the applicant has no unpaid municipality fines (G31, register lookup)."
    check_class = "C7"

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = S(ctx)
        rb: RuleBook = st["rulebook"]
        if not st["bundle"]["service"].get("requires_fines_clearance"):
            st["results"].append(rb.r("G31", "NOT_APPLICABLE", doc_role="APPLICATION", reason="service does not require fines clearance"))
            return AgentResult("skipped", "not required for this service")
        ap = st["payload"]["applicant"]
        keys = [k for k in (ap.get("emirates_id"), ap.get("trade_license_no")) if k]
        total, unavailable = 0.0, False
        ev = []
        for k in keys:
            try:
                rec = await register_lookup(ctx, "fines", k)
            except RegisterUnavailable:
                unavailable = True
                continue
            if rec and float(rec.get("unpaid_amount_aed") or 0) > 0:
                total += float(rec["unpaid_amount_aed"])
                ev.append({"source": "register:fines", "key": k, "value": rec.get("unpaid_amount_aed"), "fines": rec.get("count")})
        if total > 0:
            st["results"].append(rb.r("G31", "FAIL", doc_role="APPLICATION", conf=1.0, evidence=ev, reason=f"unpaid fines AED {total:,.0f}"))
        elif unavailable:
            st["results"].append(rb.r("G31", "UNCERTAIN", doc_role="APPLICATION", reason="fines register unavailable"))
        else:
            st["results"].append(rb.r("G31", "PASS", doc_role="APPLICATION", conf=1.0, evidence=[{"source": "register:fines", "value": 0}]))
        return AgentResult("ok", f"unpaid fines AED {total:,.0f}" if total else "no unpaid fines")


async def register_lookup(ctx: AgentContext, name: str, key) -> dict | None:
    cache = S(ctx).setdefault("register_cache", {})
    ck = (name, str(key))
    if ck in cache:
        return cache[ck]
    try:
        r = await ctx.tool(f"register.{name}", lambda: ctx.svc("integration").get(f"/v1/registers/{name}/{key}"), input={"key": str(key)})
        rec = r.get("record")
    except ServiceError as e:
        if e.status == 404:
            rec = None
        else:
            raise RegisterUnavailable(f"{name}: HTTP {e.status}")
    cache[ck] = rec
    return rec


def build_eval_context(st: dict, sd: dt.date) -> EvalContext:
    b = st["bundle"]
    docs: dict[str, DocView] = {}
    for a in st["atts"]:
        if not a.usable or a.mismatched:
            # rejected at intake (C0) or the wrong document type (G08): rules that need it become NOT_APPLICABLE and the
            # intake / classification rule reports the defect to the applicant
            continue
        an = a.analysis or {}
        ex = an.get("extraction") or {}
        fields = {k: FieldVal(v.get("value"), float(v.get("confidence") or 0), v.get("page"), v.get("bbox"))
                  for k, v in (ex.get("fields") or {}).items()}
        f = DocFile(a.attachment_id, a.effective_role, ex.get("doc_type_id") or "", a.file_name, fields,
                    float((an.get("classification") or {}).get("confidence") or 0), an.get("text_excerpt") or "",
                    int((an.get("file") or {}).get("pages") or 1), (an.get("language") or {}).get("language", ""),
                    an.get("stamp") or {}, an.get("signature") or {}, an.get("qr") or {}, (an.get("tamper") or {}).get("score"),
                    ((an.get("verification") or {}).get("issuer") or {}).get("name"), {"analysis_id": an.get("analysis_id")})
        docs.setdefault(a.effective_role, DocView(a.effective_role)).files.append(f)
    app = dict(st["payload"].get("application_data") or {})
    app["applicant"] = st["payload"]["applicant"]
    P = b["parameters"]
    return EvalContext(app=app, submission_date=sd, params=P, lists=b["lists"], docs=docs,
                       match_min=float(P.get("P04", 0.9)), grey_min=float(P.get("P05", 0.75)))


JUDGE_SYSTEM = """You are a careful compliance officer assistant for Umm Al Quwain government services.
Decide whether the stated condition HOLDS for this application, using ONLY the evidence given
(application data and fields extracted from the attached documents). If the evidence is
insufficient or ambiguous, return result null. Return JSON:
{"result": true|false|null, "confidence": 0..1, "reason": "...", "evidence": [{"doc_role": "...", "field": "...", "value": "..."}]}"""


async def llm_judge(ctx: AgentContext, purpose: str, condition: str, inputs: dict, evctx: EvalContext) -> dict:
    llm = S(ctx).get("llm")
    if llm is None:
        return {"result": None, "confidence": 0.0, "reason": "LLM judge disabled"}
    docs = {}
    for role, view in evctx.docs.items():
        if inputs and role not in inputs:
            continue
        f = view.files[0] if view.files else None
        if f:
            docs[role] = {k: {"value": v.value, "confidence": v.confidence} for k, v in f.fields.items()
                          if v.value not in (None, "") and (not inputs or not inputs.get(role) or k in inputs[role])}
    app = {k: v for k, v in evctx.app.items() if k != "applicant"}
    user = json.dumps({"condition": condition, "submission_date": evctx.submission_date.isoformat(), "application": app,
                       "applicant": evctx.app.get("applicant"), "documents": docs}, ensure_ascii=False, default=str)[:12000]
    async with ctx.tracer.span(f"agent.{purpose}", kind="agent", attributes={"condition": condition[:200]}) as sp:
        try:
            data, meta = await llm.json([{"role": "system", "content": JUDGE_SYSTEM}, {"role": "user", "content": user}],
                                        purpose=f"adjudication.{purpose}", max_tokens=500)
        except (LLMUnavailable, ValueError) as e:
            sp.set(result="unavailable")
            return {"result": None, "confidence": 0.0, "reason": f"LLM judge unavailable: {e}"}
        if not isinstance(data, dict) or data.get("_mock"):
            sp.set(result="inconclusive")
            return {"result": None, "confidence": 0.0, "reason": (data or {}).get("reason", "inconclusive") if isinstance(data, dict) else "inconclusive",
                    "provider": meta.get("provider")}
        res = data.get("result")
        res = res if isinstance(res, bool) else None
        sp.set(result=res, confidence=data.get("confidence"), provider=meta.get("provider"), model=meta.get("model"))
        return {"result": res, "confidence": float(data.get("confidence") or 0), "reason": data.get("reason"),
                "evidence": data.get("evidence") or [], "model": meta.get("model"), "provider": meta.get("provider")}


@register_agent
class ServiceRulesAgent(Agent):
    name = "service_rules"
    title = "Service business rules"
    description = "Evaluates the service's SDF rules in sequence: deterministic DSL expressions, or the LLM rule-judge for plain-language rules (C6/C7)."
    check_class = "C7"

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = S(ctx)
        b = st["bundle"]
        svc = b["service"]
        P = b["parameters"]
        thr = float(P.get("P02", 0.85))
        evctx = build_eval_context(st, submission_date(ctx))

        async def reg(name, key):
            return await register_lookup(ctx, name, key)

        async def llm_fn(task, payload):
            return await llm_judge(ctx, f"dsl_{task}", f"{task}: {json.dumps(payload, ensure_ascii=False, default=str)[:3000]}", {}, evctx)

        evctx.register, evctx.llm = reg, llm_fn
        res, n_dsl, n_llm = [], 0, 0
        missing_roles = {r["doc_role"] for r in st["results"] if r["rule_id"] in ("G05", "G06") and r["status"] == "FAIL"}
        for rule in sorted(svc["rules"], key=lambda r: r.get("seq", 0)):
            if not rule.get("active", True):
                continue
            base = {"rule_id": rule["rule_id"], "rule_version": rule.get("version", 1), "class": rule.get("class", "C7"), "scope": "service",
                    "doc_role": ", ".join(i["doc_role"] for i in rule.get("inputs", [])) or None, "attachment_id": None,
                    "outcome_on_fail": rule["on_fail"], "error_code": rule["error_code"],
                    "params": {"document": ", ".join(i["doc_role"] for i in rule.get("inputs", [])) or svc["name_en"]}}
            if rule.get("expression"):
                n_dsl += 1
                async with ctx.tracer.span(f"rule.{rule['rule_id']}", kind="rule",
                                           attributes={"expression": rule["expression"], "rule_version": rule.get("version", 1)}) as sp:
                    try:
                        o = await evaluate_rule(rule["expression"], evctx, threshold=thr)
                    except Exception as e:  # noqa: BLE001
                        o = None
                        sp.fail(str(e))
                        res.append({**base, "status": "UNCERTAIN", "confidence": 0.0, "evidence": [], "reason": f"evaluation error: {e}",
                                    "evaluation": "dsl"})
                    if o is not None:
                        sp.set(status=o.status, confidence=o.confidence)
                        sp.set_output({"status": o.status, "reason": o.reason, "evidence": o.evidence[:6]})
                        reason, status = o.reason, o.status
                        if o.status == "NOT_APPLICABLE" and (o.reason or "").startswith("missing_document"):
                            reason = f"depends on a missing document ({o.reason.split(':', 1)[1]}); reported by G05/G06"
                        if o.status == "UNCERTAIN" and (o.reason or "").startswith("app_field_missing:") and \
                                o.reason.split(":", 1)[1] in st.get("missing_app_fields", set()):
                            status = "NOT_APPLICABLE"
                            reason = f"depends on missing application field {o.reason.split(':', 1)[1]}; reported by G32"
                        res.append({**base, "status": status, "confidence": round(o.confidence, 3), "evidence": o.evidence,
                                    "reason": reason, "evaluation": "dsl"})
                continue
            n_llm += 1
            inputs = {i["doc_role"]: i.get("fields") or [] for i in rule.get("inputs", [])}
            if inputs and all(r in missing_roles for r in inputs):
                res.append({**base, "status": "NOT_APPLICABLE", "confidence": 1.0, "evidence": [],
                            "reason": "depends on a missing document; reported by G05/G06", "evaluation": "llm"})
                continue
            j = await llm_judge(ctx, "rule_judge", rule["condition"], inputs, evctx)
            if j.get("result") is None:
                status = "UNCERTAIN"
            elif float(j.get("confidence") or 0) < thr:
                status = "UNCERTAIN"
            else:
                status = "PASS" if j["result"] else "FAIL"
            res.append({**base, "status": status, "confidence": round(float(j.get("confidence") or 0), 3), "evidence": j.get("evidence") or [],
                        "reason": j.get("reason"), "evaluation": "llm", "model": j.get("model")})
        st["results"].extend(res)
        st["tool_calls"] = evctx.calls
        fails = [r for r in res if r["status"] in ("FAIL", "UNCERTAIN")]
        return AgentResult("ok" if not fails else "warning",
                           f"{len(res)} rule(s): {n_dsl} DSL, {n_llm} LLM-judged; {len(fails)} not passed",
                           {"dsl": n_dsl, "llm": n_llm, "issues": len(fails)})


@register_agent
class DecisionAgent(Agent):
    name = "decide"
    title = "Decision engine"
    description = "Aggregates rule results with precedence REJECT > REFER > RETURN > APPROVE, applies STP / AUTO_REJECT and builds bilingual messages (FR-015/016/019)."

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = S(ctx)
        b = st["bundle"]
        results = st["results"]
        d = decide(results, b["service"])
        msgs = build_messages(results, b["error_codes"])
        failed = [r for r in results if r["status"] in ("FAIL", "UNCERTAIN")]
        confs = [r["confidence"] for r in results if r.get("confidence") is not None and r["status"] in ("PASS", "FAIL")]
        extracted = {}
        for a in st["atts"]:
            ex = (a.analysis or {}).get("extraction") or {}
            extracted.setdefault(a.effective_role, []).append({
                "attachment_id": a.attachment_id, "doc_type_id": ex.get("doc_type_id"),
                "classification_confidence": (a.analysis.get("classification") or {}).get("confidence"),
                "fields": {k: {"value": v.get("value"), "confidence": v.get("confidence"), "page": v.get("page"), "bbox": v.get("bbox")}
                           for k, v in (ex.get("fields") or {}).items()}})
        st["decision"] = {**d, "messages": msgs, "failed": len(failed), "confidence": round(min(confs), 3) if confs else None,
                          "extracted": extracted}
        return AgentResult("ok", f"{d['decision']} ({d['decision_mode']}); {len(failed)} failed / uncertain rule(s)",
                           {"decision": d["decision"], "mode": d["decision_mode"]})


@register_agent
class HITLRouterAgent(Agent):
    name = "route_hitl"
    title = "Human-in-the-loop routing"
    description = "Routes REFER and recommended decisions to the officer queue of the first step of the review route (FR-017)."

    async def run(self, ctx: AgentContext) -> AgentResult:
        q = S(ctx)["decision"].get("officer_queue")
        if not q:
            return AgentResult("skipped", "straight-through: no officer action needed")
        return AgentResult("ok", f"queued to {q['queue']} ({q['priority']}, {q['reason']})")


def build_graph() -> AgentGraph:
    return AgentGraph("adjudication", [
        Node("load_sdf", LoadSDFAgent()),
        Node("validate_application", ValidateApplicationAgent(), ["load_sdf"]),
        Node("analyze_documents", DocumentAnalysisAgent(), ["load_sdf"], timeout_s=1200),
        Node("completeness", CompletenessAgent(), ["analyze_documents", "validate_application"]),
        Node("document_checks", DocumentChecksAgent(), ["completeness"]),
        Node("consistency", ConsistencyAgent(), ["completeness"]),
        Node("fines", FinesAgent(), ["load_sdf"]),
        Node("service_rules", ServiceRulesAgent(), ["completeness"], timeout_s=600),
        Node("decide", DecisionAgent(), ["document_checks", "consistency", "fines", "service_rules"]),
        Node("route_hitl", HITLRouterAgent(), ["decide"]),
    ], title="Adjudication pipeline")


def results_summary(results: list[dict]) -> dict:
    out: dict = {}
    for r in results:
        c = out.setdefault(r["class"], {"PASS": 0, "FAIL": 0, "UNCERTAIN": 0, "NOT_APPLICABLE": 0})
        c[r["status"]] = c.get(r["status"], 0) + 1
    return out


def outcome_of(r: dict) -> str | None:
    return effective_outcome(r)


def doc_number(analysis: dict) -> str | None:
    n = (analysis.get("verification") or {}).get("document_number")
    return re.sub(r"\s", "", str(n)) if n else None
