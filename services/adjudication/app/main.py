"""adjudication - adjudicates service applications (metadata + attachments) and delivers the decision
(service 1 of the platform). Digital UAQ pushes applications (INT-01) and pulls decisions (INT-02);
webhooks deliver asynchronous status events (FR-027). Officers confirm or override recommended
decisions in the workbench (FR-017/018). Every step is traced and written to a hash-chained
evidence ledger (FR-031, NFR-010).
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import hmac
import json
import logging
import time
import uuid
from functools import lru_cache
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from idp_common.agents import AgentContext
from idp_common.audit import AuditLog
from idp_common.config import BaseServiceSettings
from idp_common.db import Json
from idp_common.http import ServiceError
from idp_common.jobqueue import JobQueue
from idp_common.llm import LLMClient
from idp_common.schemas import ApplicationIn
from idp_common.security import Principal
from idp_common.service import ServiceRuntime, create_app
from idp_common.storage import ObjectStore, sha256_hex

from . import analytics
from .decision import canonical, ledger_hash
from .global_rules import Att
from .pipeline import build_graph, doc_number, results_summary

log = logging.getLogger("adjudication")


class Settings(BaseServiceSettings):
    service_name: str = "adjudication"
    db_schema: str = "adjudication"
    llm_judge_enabled: bool = True
    worker_concurrency: int = 4
    webhook_secret: str = "webhook-secret-change-me"
    webhook_max_attempts: int = 6
    push_permit_updates: bool = True
    storage_encryption_key: str = ""
    max_attachments: int = 40
    officer_sla_hours: int = 24


@lru_cache
def settings() -> Settings:
    return Settings()


S = settings()
ROOT = Path(__file__).resolve().parents[1]
rt = ServiceRuntime(S, migrations_dir=ROOT / "migrations", token_scope="sdf:read docintel:analyze llm:invoke registers:read idp.decisions:read")
audit = AuditLog(rt.db, S.service_name)
jobs = JobQueue(rt.db)
GRAPH = build_graph()
_store: ObjectStore | None = None

api = APIRouter(prefix="/v1", tags=["applications (Digital UAQ)"])
officer = APIRouter(prefix="/v1", tags=["officer workbench"])
dash = APIRouter(prefix="/v1", tags=["dashboard & traceability"])

SUBMIT = rt.require(scopes=["idp.applications:write"], roles=["admin"])
READ_DECISION = rt.require(scopes=["idp.decisions:read"], roles=["admin", "approver", "reviewer", "sdf_author"])
READ = rt.require(scopes=["idp.applications:read"], roles=["admin", "approver", "reviewer", "sdf_author"])
ACT = rt.require(scopes=["idp.officer:act"], roles=["admin", "approver"])


def store() -> ObjectStore:
    global _store
    if _store is None:
        _store = ObjectStore(S.storage_backend, S.storage_fs_root, S.s3_bucket,
                             {"endpoint": S.s3_endpoint, "access_key": S.s3_access_key, "secret_key": S.s3_secret_key, "secure": S.s3_secure},
                             S.storage_encryption_key or None)
    return _store


def services() -> dict:
    return {"sdf": rt.client("sdf", S.sdf_registry_url, timeout=30), "docintel": rt.client("docintel", S.docintel_url, timeout=1200),
            "integration": rt.client("integration", S.integration_url, timeout=20)}


# --------------------------------------------------------------------------- ledger
async def ledger_append(app_id, entry_type: str, payload: dict, actor: str = "engine", conn=None) -> str:
    from idp_common.db import dumps as _dumps

    payload = json.loads(_dumps(payload))  # hash exactly the stored representation

    async def _do(c):
        last = await rt.db.fetch_one("SELECT seq, hash FROM evidence_ledger WHERE application_id=:a ORDER BY seq DESC LIMIT 1 FOR UPDATE",
                                     {"a": app_id}, conn=c)
        seq, prev = (last["seq"] + 1, last["hash"]) if last else (1, "0" * 64)
        h = ledger_hash(prev, entry_type, payload)
        await rt.db.execute("INSERT INTO evidence_ledger(application_id, seq, entry_type, payload, prev_hash, hash, actor) "
                            "VALUES (:a,:s,:t,CAST(:p AS jsonb),:prev,:h,:actor)",
                            {"a": app_id, "s": seq, "t": entry_type, "p": Json(payload), "prev": prev, "h": h, "actor": actor}, conn=c)
        return h

    if conn is not None:
        return await _do(conn)
    async with rt.db.begin() as c:
        await rt.db.execute("SELECT pg_advisory_xact_lock(hashtext(:a))", {"a": str(app_id)}, conn=c)
        return await _do(c)


async def ledger_verify(app_id) -> dict:
    rows = await rt.db.fetch_all("SELECT seq, entry_type, payload, prev_hash, hash FROM evidence_ledger WHERE application_id=:a ORDER BY seq",
                                 {"a": app_id})
    prev = "0" * 64
    for r in rows:
        if r["prev_hash"] != prev or ledger_hash(prev, r["entry_type"], json.loads(canonical(r["payload"]))) != r["hash"]:
            return {"valid": False, "broken_at_seq": r["seq"], "entries": len(rows)}
        prev = r["hash"]
    return {"valid": True, "entries": len(rows), "head": prev}


# --------------------------------------------------------------------------- intake
def payload_hash(body: ApplicationIn) -> str:
    d = body.model_dump(mode="json")
    for a in d.get("attachments", []):
        if a.get("content_base64"):
            a["content_base64"] = hashlib.sha256(a["content_base64"].encode()).hexdigest()
    return hashlib.sha256(canonical(d).encode()).hexdigest()


async def create_application(body: ApplicationIn, p: Principal, files: dict[str, tuple[bytes, str]] | None = None) -> tuple[dict, bool]:
    ph = payload_hash(body)
    existing = await rt.db.fetch_one("SELECT id, payload_hash, status FROM applications WHERE request_id=:r", {"r": body.request_id})
    if existing:
        if existing["payload_hash"] != ph:
            raise HTTPException(409, f"request_id {body.request_id} already submitted with a different payload")
        return existing, False
    if len(body.attachments) > S.max_attachments:
        raise HTTPException(413, f"too many attachments (max {S.max_attachments})")
    try:
        bundle = await services()["sdf"].get("/v1/resolve", params={"service_id": body.service_id, "at": body.submission_date.isoformat(),
                                                                    **({"version": body.sdf_version} if body.sdf_version else {})})
    except ServiceError as e:
        if e.status == 404:
            raise HTTPException(422, f"unknown service_id {body.service_id}")
        raise HTTPException(422 if e.status == 409 else 503, f"SDF unavailable: {e.body[:200]}")
    svc = bundle["service"]
    app_id = uuid.uuid4()
    att_rows = []
    for a in body.attachments:
        if files and a.attachment_id in files:
            data, _ = files[a.attachment_id]
        elif a.content_base64:
            try:
                data = base64.b64decode(a.content_base64)
            except Exception:  # noqa: BLE001
                raise HTTPException(422, f"attachment {a.attachment_id}: invalid base64")
        elif a.storage_uri:
            try:
                data = await store().get(a.storage_uri)
            except Exception:  # noqa: BLE001
                raise HTTPException(422, f"attachment {a.attachment_id}: storage_uri not readable")
        else:
            raise HTTPException(422, f"attachment {a.attachment_id}: content_base64, storage_uri or multipart file required")
        sha = sha256_hex(data)
        if a.sha256 and a.sha256.lower() != sha:
            raise HTTPException(422, f"attachment {a.attachment_id}: sha256 mismatch (transfer corrupted)")
        uri = await store().put(f"applications/{app_id}/{a.attachment_id}/{a.file_name}", data, a.mime_type)
        att_rows.append({"app": app_id, "aid": a.attachment_id, "role": a.slot_role, "f": a.file_name, "m": a.mime_type,
                         "s": len(data), "sha": sha, "u": uri})
    async with rt.db.begin() as c:
        row = await rt.db.fetch_one(
            """INSERT INTO applications(id, request_id, payload_hash, service_id, service_name, department, ai_level, stp_eligible,
                 sdf_requested, channel, applicant, application_data, submission_date, callback_url, submitted_by)
               VALUES (:id,:r,:ph,:s,:sn,:d,:ai,:stp,:sv,:ch,CAST(:ap AS jsonb),CAST(:ad AS jsonb),:sd,:cb,:by) RETURNING id, status""",
            {"id": app_id, "r": body.request_id, "ph": ph, "s": body.service_id, "sn": svc["name_en"], "d": svc.get("department"),
             "ai": svc.get("ai_level"), "stp": svc.get("stp_eligible"), "sv": body.sdf_version, "ch": body.channel,
             "ap": body.applicant.model_dump(), "ad": Json(body.application_data), "sd": body.submission_date, "cb": body.callback_url,
             "by": p.client_id or p.sub}, conn=c)
        if att_rows:
            await rt.db.execute_many(
                "INSERT INTO attachments(application_id, attachment_id, slot_role, file_name, mime_type, size_bytes, sha256, storage_uri) "
                "VALUES (:app,:aid,:role,:f,:m,:s,:sha,:u)", att_rows, conn=c)
        await ledger_append(app_id, "received", {"request_id": body.request_id, "service_id": body.service_id, "channel": body.channel,
                                                 "payload_hash": ph, "attachments": [{"attachment_id": r["aid"], "slot_role": r["role"],
                                                                                      "sha256": r["sha"], "size": r["s"]} for r in att_rows],
                                                 "submitted_by": p.client_id or p.sub}, actor=p.actor(), conn=c)
    await audit.record(p.actor(), "application.submit", "application", str(app_id),
                       {"request_id": body.request_id, "service_id": body.service_id, "attachments": len(att_rows)}, actor_type=p.token_type)
    await enqueue_webhook(app_id, "application.received")
    return row, True


@api.post("/applications", status_code=202)
async def submit(body: ApplicationIn, wait: bool = Query(False, description="process synchronously and return the decision"),
                 p: Principal = Depends(SUBMIT)):
    row, created = await create_application(body, p)
    if created:
        if wait:
            await process_application(row["id"])
        else:
            await jobs.enqueue("adjudicate", {"application_id": str(row["id"])}, dedupe_key=str(row["id"]))
    resp = await decision_response(row["id"])
    return JSONResponse(status_code=200 if (wait or not created) else 202, content=resp)


@api.post("/applications/multipart", status_code=202)
async def submit_multipart(metadata: str = Form(..., description="ApplicationIn JSON; attachments without content"),
                           files: list[UploadFile] = File(...), wait: bool = Query(False), p: Principal = Depends(SUBMIT)):
    body = ApplicationIn.model_validate_json(metadata)
    blobs = {}
    by_name = {f.filename: f for f in files}
    for a in body.attachments:
        f = by_name.get(a.attachment_id) or by_name.get(a.file_name)
        if f is None:
            raise HTTPException(422, f"file part missing for attachment {a.attachment_id}")
        blobs[a.attachment_id] = (await f.read(), f.content_type or a.mime_type)
    row, created = await create_application(body, p, blobs)
    if created:
        if wait:
            await process_application(row["id"])
        else:
            await jobs.enqueue("adjudicate", {"application_id": str(row["id"])}, dedupe_key=str(row["id"]))
    return JSONResponse(status_code=200 if (wait or not created) else 202, content=await decision_response(row["id"]))


@api.post("/attachments", status_code=201)
async def upload_attachment(file: UploadFile = File(...), p: Principal = Depends(SUBMIT)):
    """Claim-check upload: store the file first, then reference it by storage_uri in the application."""
    data = await file.read()
    key = f"uploads/{uuid.uuid4().hex}/{file.filename}"
    uri = await store().put(key, data, file.content_type or "application/octet-stream")
    return {"storage_uri": uri, "sha256": sha256_hex(data), "size_bytes": len(data)}


async def _app_by_ref(ref: str) -> dict:
    try:
        uid = uuid.UUID(ref)
        row = await rt.db.fetch_one("SELECT * FROM applications WHERE id=:id", {"id": uid})
    except ValueError:
        row = None
    if not row:
        row = await rt.db.fetch_one("SELECT * FROM applications WHERE request_id=:r", {"r": ref})
    if not row:
        raise HTTPException(404, "application not found")
    return row


@api.get("/applications/{ref}/decision")
async def get_decision(ref: str, p: Principal = Depends(READ_DECISION)):
    row = await _app_by_ref(ref)
    return await decision_response(row["id"])


@api.get("/applications/{ref}/status")
async def get_status(ref: str, p: Principal = Depends(READ_DECISION)):
    row = await _app_by_ref(ref)
    return {"request_id": row["request_id"], "application_id": str(row["id"]), "status": row["status"], "decision": row["decision"],
            "decision_mode": row["decision_mode"], "final_decision": row["final_decision"], "updated_at": row["updated_at"].isoformat()}


async def decision_response(app_id) -> dict:
    row = await rt.db.fetch_one("SELECT * FROM applications WHERE id=:id", {"id": app_id})
    rr = await rt.db.fetch_all(
        "SELECT rule_id, rule_version, class, scope, doc_role, attachment_id, status, outcome_on_fail, effective_outcome, confidence, "
        "error_code, evaluation, reason, evidence, message_en, message_ar FROM rule_results WHERE application_id=:a "
        "AND run_no=(SELECT coalesce(max(run_no),0) FROM rule_results WHERE application_id=:a) ORDER BY id", {"a": app_id})
    final = None
    if row["final_decision"]:
        final = {"decision": row["final_decision"], "by": row["final_by"], "at": row["final_at"].isoformat() if row["final_at"] else None}
    return {
        "request_id": row["request_id"], "application_id": str(row["id"]), "service_id": row["service_id"],
        "sdf_version": row["sdf_version"], "status": row["status"], "decision": row["decision"], "decision_mode": row["decision_mode"],
        "final_decision": final, "confidence": row["confidence"],
        "rule_results": [{**r, "class": r["class"]} for r in rr if r["status"] != "NOT_APPLICABLE" or r["scope"] == "service"],
        "messages": row["messages"] or [], "extracted_data": row["extracted_data"] or {},
        "officer_queue": row["officer_queue"], "model_versions": row["model_versions"] or {},
        "processed_at": row["decided_at"].isoformat() if row["decided_at"] else None, "processing_ms": row["processing_ms"],
        "audit_id": str(row["id"]), "trace_id": row["trace_id"], "error": row["error"],
    }


# --------------------------------------------------------------------------- processing
async def process_application(app_id) -> None:
    row = await rt.db.fetch_one("SELECT * FROM applications WHERE id=:id", {"id": app_id})
    if not row:
        return
    t0 = time.perf_counter()
    await rt.db.execute("UPDATE applications SET status='processing', attempts=attempts+1, updated_at=now() WHERE id=:id", {"id": app_id})
    att_db = await rt.db.fetch_all("SELECT * FROM attachments WHERE application_id=:a ORDER BY created_at, attachment_id", {"a": app_id})
    payload = {"request_id": row["request_id"], "service_id": row["service_id"], "sdf_version": row["sdf_requested"],
               "submission_date": row["submission_date"].isoformat(), "channel": row["channel"], "applicant": row["applicant"],
               "application_data": row["application_data"]}
    atts = [Att(a["attachment_id"], a["slot_role"], a["file_name"], a["slot_role"], None, sha256=a["sha256"]) for a in att_db]
    llm = LLMClient(rt.client("llm", S.llm_gateway_url, timeout=300), rt.tracer) if S.llm_judge_enabled else None
    state = {"application_id": str(app_id), "payload": payload, "atts": atts, "att_rows": {a["attachment_id"]: a for a in att_db},
             "results": [], "db": rt.db, "llm": llm}
    ctx = AgentContext(rt.tracer, state, services())
    async with rt.tracer.span("application.adjudicate", kind="graph", new_trace=True, application_id=str(app_id),
                              attributes={"request_id": row["request_id"], "service_id": row["service_id"]}) as root:
        rt.tracer.set_baggage(application_id=str(app_id))
        runs = await GRAPH.run(ctx)
        trace_id = root.trace_id
        root.set(decision=(state.get("decision") or {}).get("decision"))
    ms = round((time.perf_counter() - t0) * 1000, 1)
    try:
        await persist(app_id, row, state, runs, trace_id, ms)
    except Exception as e:  # noqa: BLE001 - never leave an application stuck in 'processing'
        log.exception("persist failed for %s", app_id)
        state.pop("decision", None)
        state["fatal"] = f"persist failed: {type(e).__name__}: {str(e)[:500]}"
        await persist(app_id, row, state, runs, trace_id, ms)


async def persist(app_id, row: dict, st: dict, runs: dict, trace_id: str, ms: float) -> None:
    b = st.get("bundle")
    d = st.get("decision")
    if not b or not d:
        err = st.get("fatal") or "; ".join(f"{k}: {v.error}" for k, v in runs.items() if v.status == "error") or "pipeline incomplete"
        await rt.db.execute(
            "UPDATE applications SET status='failed', decision='REFER', decision_mode='recommended', error=:e, trace_id=:t, processing_ms=:ms, "
            "officer_queue=CAST(:q AS jsonb), updated_at=now(), decided_at=now() WHERE id=:id",
            {"e": err[:2000], "t": trace_id, "ms": ms, "q": {"queue": "IDP/Operations", "priority": "high", "reason": "system_error"}, "id": app_id})
        await ledger_append(app_id, "processing_failed", {"error": err[:2000], "trace_id": trace_id})
        await create_task(app_id, row["service_id"], row["department"], {"queue": "IDP/Operations", "priority": "high", "reason": "system_error"}, "REFER")
        return
    run_no = int(await rt.db.fetch_val("SELECT coalesce(max(run_no),0)+1 FROM rule_results WHERE application_id=:a", {"a": app_id}))
    svc = b["service"]
    results = st["results"]
    rows = [{"a": app_id, "run": run_no, "rid": r["rule_id"], "rv": r.get("rule_version", 1), "c": r["class"], "sc": r["scope"],
             "dr": r.get("doc_role"), "att": r.get("attachment_id"), "st": r["status"], "of": r.get("outcome_on_fail"),
             "eo": r.get("effective_outcome"), "conf": r.get("confidence"), "ec": r.get("error_code") if r["status"] in ("FAIL", "UNCERTAIN") else None,
             "ev": r.get("evaluation"), "rs": (r.get("reason") or "")[:2000] or None,
             "evd": Json(r.get("evidence") or []), "me": r.get("message_en") if r["status"] in ("FAIL", "UNCERTAIN") else None,
             "ma": r.get("message_ar") if r["status"] in ("FAIL", "UNCERTAIN") else None} for r in results]
    model_versions = {"sdf_release": b["release"]["version"], "sdf_content_hash": b["release"].get("content_hash"),
                      "service_version": svc["version"], "pipeline": "adjudication-1.0",
                      "docintel": next((a.analysis.get("model_versions") for a in st["atts"] if a.analysis), None),
                      "rule_versions": {r["rule_id"]: r.get("rule_version", 1) for r in results if r["scope"] == "service"}}
    status = "decided" if d["decision_mode"] == "auto" else "officer_review"
    final = d["decision"] if d["decision_mode"] == "auto" else None
    async with rt.db.begin() as c:
        await rt.db.execute_many(
            "INSERT INTO rule_results(application_id, run_no, rule_id, rule_version, class, scope, doc_role, attachment_id, status, "
            "outcome_on_fail, effective_outcome, confidence, error_code, evaluation, reason, evidence, message_en, message_ar) "
            "VALUES (:a,:run,:rid,:rv,:c,:sc,:dr,:att,:st,:of,:eo,:conf,:ec,:ev,:rs,CAST(:evd AS jsonb),:me,:ma)", rows, conn=c)
        for a in st["atts"]:
            cls = (a.analysis or {}).get("classification") or {}
            await rt.db.execute(
                "UPDATE attachments SET effective_role=:er, analysis_id=:aid, doc_type_id=:dt, classification_confidence=:cc, status=:s, "
                "document_number=:dn, analysis=CAST(:an AS jsonb) WHERE application_id=:app AND attachment_id=:att",
                {"er": a.effective_role, "aid": (a.analysis or {}).get("analysis_id"), "dt": (a.analysis.get("extraction") or {}).get("doc_type_id") if a.analysis else None,
                 "cc": cls.get("confidence"), "s": a.status, "dn": doc_number(a.analysis or {}),
                 "an": Json(compact_analysis(a.analysis or {})), "app": app_id, "att": a.attachment_id}, conn=c)
        await rt.db.execute(
            "UPDATE applications SET status=:s, decision=:d, decision_mode=:m, final_decision=CAST(:f AS text), final_by=CAST(:fb AS text), "
            "final_at=CASE WHEN CAST(:f AS text) IS NULL THEN NULL ELSE now() END, officer_queue=CAST(:q AS jsonb), priority=:pr, confidence=:conf, messages=CAST(:msg AS jsonb), "
            "extracted_data=CAST(:ex AS jsonb), model_versions=CAST(:mv AS jsonb), sdf_version=:sv, processing_ms=:ms, trace_id=:t, "
            "error=NULL, updated_at=now(), decided_at=now() WHERE id=:id",
            {"s": status, "d": d["decision"], "m": d["decision_mode"], "f": final, "fb": "engine (STP)" if final else None,
             "q": d["officer_queue"] if d["officer_queue"] else None, "pr": d["priority"], "conf": d["confidence"], "msg": Json(d["messages"]),
             "ex": d["extracted"], "mv": model_versions, "sv": b["release"]["version"], "ms": ms, "t": trace_id, "id": app_id}, conn=c)
        await rt.db.execute("SELECT pg_advisory_xact_lock(hashtext(:a))", {"a": str(app_id)}, conn=c)
        await ledger_append(app_id, "sdf_resolved", {"sdf_release": b["release"]["version"], "content_hash": b["release"].get("content_hash"),
                                                     "service_id": svc["service_id"], "service_version": svc["version"]}, conn=c)
        for a in st["atts"]:
            an = a.analysis or {}
            await ledger_append(app_id, "document_analysed", {
                "attachment_id": a.attachment_id, "slot_role": a.slot_role, "effective_role": a.effective_role, "sha256": a.sha256,
                "analysis_id": an.get("analysis_id"), "doc_type_id": (an.get("classification") or {}).get("doc_type_id"),
                "classification_confidence": (an.get("classification") or {}).get("confidence"),
                "fields": {k: {"value": v.get("value"), "confidence": v.get("confidence")} for k, v in ((an.get("extraction") or {}).get("fields") or {}).items()},
                "tamper_score": (an.get("tamper") or {}).get("score"), "model_versions": an.get("model_versions")}, conn=c)
        await ledger_append(app_id, "rules_evaluated", {
            "run_no": run_no, "summary": results_summary(results),
            "results": [{"rule_id": r["rule_id"], "v": r.get("rule_version", 1), "doc_role": r.get("doc_role"), "status": r["status"],
                         "confidence": r.get("confidence"), "error_code": r.get("error_code") if r["status"] in ("FAIL", "UNCERTAIN") else None}
                        for r in results]}, conn=c)
        await ledger_append(app_id, "decision", {"decision": d["decision"], "decision_mode": d["decision_mode"], "officer_queue": d["officer_queue"],
                                                 "notes": d["notes"], "trace_id": trace_id, "processing_ms": ms, "model_versions": model_versions}, conn=c)
    if d["officer_queue"]:
        await create_task(app_id, svc["service_id"], svc.get("department"), d["officer_queue"], d["decision"])
    await audit.record("engine", "application.decide", "application", str(app_id),
                       {"decision": d["decision"], "mode": d["decision_mode"], "sdf": b["release"]["version"]}, actor_type="system", trace_id=trace_id)
    await enqueue_webhook(app_id, "application.decided" if final else "application.referred")
    if final:
        await on_final(app_id, final)


def compact_analysis(an: dict) -> dict:
    keep = ("analysis_id", "status", "file", "quality", "language", "text_source", "ocr_confidence", "classification", "extraction",
            "qr", "stamp", "signature", "tamper", "verification", "parts", "summary", "agents", "processing_ms", "trace_id", "page_images",
            "model_versions", "text_excerpt")
    out = {k: an.get(k) for k in keep if k in an}
    if "classification" in out and out["classification"]:
        out["classification"] = {k: v for k, v in out["classification"].items() if k != "top_lexical"}
    return out


async def create_task(app_id, service_id, department, q: dict, recommended: str) -> None:
    await rt.db.execute("UPDATE officer_tasks SET status='cancelled' WHERE application_id=:a AND status IN ('open','assigned')", {"a": app_id})
    await rt.db.execute(
        "INSERT INTO officer_tasks(application_id, service_id, department, queue, priority, reason, recommended_decision, due_at) "
        "VALUES (:a,:s,:d,:q,:p,:r,:rd, now() + make_interval(hours => :h))",
        {"a": app_id, "s": service_id, "d": department, "q": q["queue"], "p": q["priority"], "r": q["reason"], "rd": recommended,
         "h": S.officer_sla_hours if q["priority"] != "high" else max(4, S.officer_sla_hours // 3)})


async def on_final(app_id, decision: str) -> None:
    if decision == "APPROVE" and S.push_permit_updates:
        await jobs.enqueue("outbound", {"application_id": str(app_id)}, dedupe_key=f"outbound-{app_id}")


# --------------------------------------------------------------------------- webhooks & outbound (FR-024/025/027)
async def enqueue_webhook(app_id, event_type: str) -> None:
    row = await rt.db.fetch_one("SELECT * FROM applications WHERE id=:id", {"id": app_id})
    if not row or not row["callback_url"]:
        return
    event_id = f"evt_{uuid.uuid4().hex}"
    payload = {"event_id": event_id, "event_type": event_type, "occurred_at": dt.datetime.now(dt.timezone.utc).isoformat(),
               "request_id": row["request_id"], "application_id": str(row["id"]), "service_id": row["service_id"],
               "status": row["status"], "decision": row["decision"], "decision_mode": row["decision_mode"],
               "final_decision": row["final_decision"], "decision_url": f"/v1/applications/{row['request_id']}/decision"}
    await rt.db.execute("INSERT INTO webhook_deliveries(application_id, event_id, event_type, url, payload) VALUES (:a,:e,:t,:u,CAST(:p AS jsonb))",
                        {"a": app_id, "e": event_id, "t": event_type, "u": row["callback_url"], "p": payload})
    await jobs.enqueue("webhook", {"event_id": event_id}, max_attempts=S.webhook_max_attempts, dedupe_key=event_id)


async def deliver_webhook(job: dict) -> None:
    w = await rt.db.fetch_one("SELECT * FROM webhook_deliveries WHERE event_id=:e", {"e": job["event_id"]})
    if not w or w["status"] == "delivered":
        return
    raw = json.dumps(w["payload"], ensure_ascii=False, default=str).encode()
    sig = "sha256=" + hmac.new(S.webhook_secret.encode(), raw, hashlib.sha256).hexdigest()
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(w["url"], content=raw, headers={"content-type": "application/json", "x-idp-signature": sig,
                                                             "x-idp-event-id": w["event_id"], "x-idp-event-type": w["event_type"]})
        code, err = r.status_code, None if r.status_code < 300 else r.text[:500]
    except Exception as e:  # noqa: BLE001
        code, err = None, str(e)[:500]
    ok = code is not None and code < 300
    await rt.db.execute("UPDATE webhook_deliveries SET attempts=attempts+1, last_status=:c, last_error=:e, status=:s, "
                        "delivered_at=CASE WHEN :ok THEN now() ELSE NULL END WHERE event_id=:id",
                        {"c": code, "e": err, "s": "delivered" if ok else "failed", "ok": ok, "id": w["event_id"]})
    if not ok:
        raise RuntimeError(f"webhook delivery failed: {code} {err}")


async def outbound_push(job: dict) -> None:
    row = await rt.db.fetch_one("SELECT * FROM applications WHERE id=:id", {"id": uuid.UUID(job["application_id"])})
    if not row:
        return
    path = "/v1/licensing-system/updates" if row["department"] == "DED" else "/v1/permit-system/updates"
    await services()["integration"].post(path, json={"request_id": row["request_id"], "service_id": row["service_id"],
                                                     "final_decision": row["final_decision"], "extracted_data": row["extracted_data"],
                                                     "applicant": row["applicant"], "decided_at": str(row["final_at"])})
    await ledger_append(row["id"], "outbound_update", {"target": path, "final_decision": row["final_decision"]})


# --------------------------------------------------------------------------- officer workbench
@officer.get("/officer/queue")
async def queue(status: str = "open", service_id: str | None = None, department: str | None = None, mine: bool = False,
                limit: int = 200, p: Principal = Depends(READ)):
    rows = await rt.db.fetch_all(
        """SELECT t.*, a.request_id, a.service_name, a.decision, a.decision_mode, a.applicant, a.confidence, a.submission_date,
                  a.channel, a.status AS application_status
           FROM officer_tasks t JOIN applications a ON a.id=t.application_id
           WHERE (:st = 'all' OR t.status = ANY(string_to_array(:st, ',')))
             AND (CAST(:svc AS text) IS NULL OR t.service_id = :svc) AND (CAST(:dep AS text) IS NULL OR t.department = :dep)
           ORDER BY CASE t.priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END, t.created_at LIMIT :l""",
        {"st": "open,assigned" if status == "open" else status, "svc": service_id, "dep": department, "l": min(limit, 1000)})
    out = [r for r in rows if p.can_act_on_service(r["service_id"]) or "reviewer" in p.roles]
    if mine:
        out = [r for r in out if r["assigned_to"] == p.actor()]
    return out


@officer.post("/officer/tasks/{task_id}/claim")
async def claim(task_id: uuid.UUID, p: Principal = Depends(ACT)):
    t = await rt.db.fetch_one("SELECT * FROM officer_tasks WHERE id=:id", {"id": task_id})
    if not t:
        raise HTTPException(404, "task not found")
    if not p.can_act_on_service(t["service_id"]):
        raise HTTPException(403, f"not an approver for {t['service_id']}")
    await rt.db.execute("UPDATE officer_tasks SET status='assigned', assigned_to=:u WHERE id=:id AND status IN ('open','assigned')",
                        {"u": p.actor(), "id": task_id})
    await rt.db.execute("INSERT INTO officer_actions(application_id, task_id, actor, action) VALUES (:a,:t,:u,'claim')",
                        {"a": t["application_id"], "t": task_id, "u": p.actor()})
    return {"task_id": str(task_id), "assigned_to": p.actor()}


class OfficerDecisionIn(BaseModel):
    action: str  # confirm | override | request_info
    decision: str | None = None  # APPROVE | RETURN | REJECT (override)
    reason: str | None = None
    rule_overrides: list[dict] | None = None  # [{rule_id, doc_role, status, note}]
    messages: list[dict] | None = None  # officer-authored applicant messages for request_info / override


@officer.post("/applications/{app_id}/officer-decision")
async def officer_decision(app_id: uuid.UUID, body: OfficerDecisionIn, request: Request, p: Principal = Depends(ACT)):
    row = await rt.db.fetch_one("SELECT * FROM applications WHERE id=:id", {"id": app_id})
    if not row:
        raise HTTPException(404, "application not found")
    if not p.can_act_on_service(row["service_id"]):
        raise HTTPException(403, f"not an approver for {row['service_id']} (BRD 5.8)")
    if row["status"] not in ("officer_review", "failed"):
        raise HTTPException(409, f"application is {row['status']}; no officer decision pending")
    if body.action == "confirm":
        if row["decision"] == "REFER":
            raise HTTPException(422, "a REFER has no recommendation to confirm; use override with a decision")
        final = row["decision"]
    elif body.action == "override":
        if body.decision not in ("APPROVE", "RETURN", "REJECT"):
            raise HTTPException(422, "override requires decision APPROVE | RETURN | REJECT")
        if not (body.reason and len(body.reason.strip()) >= 10):
            raise HTTPException(422, "a reason of at least 10 characters is mandatory for overrides (FR-018)")
        final = body.decision
    elif body.action == "request_info":
        if not (body.reason and len(body.reason.strip()) >= 10):
            raise HTTPException(422, "a reason is required when requesting information from the applicant")
        final = "RETURN"
    else:
        raise HTTPException(422, "action must be confirm | override | request_info")
    messages = row["messages"] or []
    if body.messages:
        messages = messages + [{**m, "error_code": m.get("error_code", "OFFICER"), "audience": "Applicant", "outcome": final} for m in body.messages]
    elif body.action == "request_info":
        messages = messages + [{"error_code": "OFFICER", "message_en": body.reason, "message_ar": body.reason, "outcome": "RETURN"}]
    async with rt.db.begin() as c:
        task = await rt.db.fetch_one("SELECT id FROM officer_tasks WHERE application_id=:a AND status IN ('open','assigned') ORDER BY created_at DESC LIMIT 1",
                                     {"a": app_id}, conn=c)
        await rt.db.execute(
            "UPDATE applications SET status='closed', final_decision=:f, final_by=:u, final_at=now(), messages=CAST(:m AS jsonb), updated_at=now() WHERE id=:id",
            {"f": final, "u": p.actor(), "m": Json(messages), "id": app_id}, conn=c)
        if task:
            await rt.db.execute("UPDATE officer_tasks SET status='done', final_decision=:f, comment=:r, completed_at=now(), assigned_to=coalesce(assigned_to,:u) WHERE id=:id",
                                {"f": final, "r": body.reason, "u": p.actor(), "id": task["id"]}, conn=c)
        await rt.db.execute(
            "INSERT INTO officer_actions(application_id, task_id, actor, action, from_decision, to_decision, reason, rule_overrides) "
            "VALUES (:a,:t,:u,:act,:fd,:td,:r,CAST(:ro AS jsonb))",
            {"a": app_id, "t": task["id"] if task else None, "u": p.actor(), "act": body.action, "fd": row["decision"], "td": final,
             "r": body.reason, "ro": Json(body.rule_overrides or [])}, conn=c)
        await rt.db.execute("SELECT pg_advisory_xact_lock(hashtext(:a))", {"a": str(app_id)}, conn=c)
        await ledger_append(app_id, "officer_decision", {"action": body.action, "engine_decision": row["decision"], "final_decision": final,
                                                         "officer": p.actor(), "reason": body.reason, "rule_overrides": body.rule_overrides or []},
                            actor=p.actor(), conn=c)
    await audit.record(p.actor(), f"officer.{body.action}", "application", str(app_id),
                       {"from": row["decision"], "to": final, "reason": body.reason, "service_id": row["service_id"]}, ip=AuditLog.ip_of(request))
    await enqueue_webhook(app_id, "decision.final")
    await on_final(app_id, final)
    return await decision_response(app_id)


@officer.post("/applications/{app_id}/reprocess")
async def reprocess(app_id: uuid.UUID, request: Request, sdf_version: str | None = None, p: Principal = Depends(rt.require(roles=["admin"]))):
    row = await rt.db.fetch_one("SELECT * FROM applications WHERE id=:id", {"id": app_id})
    if not row:
        raise HTTPException(404, "application not found")
    await rt.db.execute("UPDATE applications SET sdf_requested=coalesce(:v, sdf_requested), final_decision=NULL, final_by=NULL, final_at=NULL WHERE id=:id",
                        {"v": sdf_version, "id": app_id})
    await rt.db.execute("INSERT INTO officer_actions(application_id, actor, action, reason) VALUES (:a,:u,'reprocess',:r)",
                        {"a": app_id, "u": p.actor(), "r": f"sdf_version={sdf_version}"})
    await audit.record(p.actor(), "application.reprocess", "application", str(app_id), {"sdf_version": sdf_version}, ip=AuditLog.ip_of(request))
    await process_application(app_id)
    return await decision_response(app_id)


# --------------------------------------------------------------------------- dashboard / traceability
@dash.get("/applications")
async def list_applications(status: str | None = None, decision: str | None = None, service_id: str | None = None,
                            department: str | None = None, q: str | None = None, date_from: dt.datetime | None = None,
                            date_to: dt.datetime | None = None, limit: int = 50, offset: int = 0, _: Principal = Depends(READ)):
    where = ["1=1"]
    params: dict = {"l": min(limit, 500), "o": offset}
    for col, val in (("status", status), ("decision", decision), ("service_id", service_id), ("department", department)):
        if val:
            where.append(f"{col} = :{col}")
            params[col] = val
    if q:
        where.append("(request_id ILIKE :q OR service_name ILIKE :q OR applicant::text ILIKE :q)")
        params["q"] = f"%{q}%"
    if date_from:
        where.append("created_at >= :df")
        params["df"] = date_from
    if date_to:
        where.append("created_at <= :dt")
        params["dt"] = date_to
    w = " AND ".join(where)
    rows = await rt.db.fetch_all(
        f"SELECT id, request_id, service_id, service_name, department, channel, applicant, status, decision, decision_mode, final_decision, "
        f"confidence, processing_ms, created_at, decided_at, priority FROM applications WHERE {w} ORDER BY created_at DESC LIMIT :l OFFSET :o", params)
    total = await rt.db.fetch_val(f"SELECT count(*) FROM applications WHERE {w}", {k: v for k, v in params.items() if k not in ("l", "o")})
    return {"total": total, "items": rows}


@dash.get("/applications/{app_id}")
async def application_detail(app_id: uuid.UUID, _: Principal = Depends(READ)):
    row = await rt.db.fetch_one("SELECT * FROM applications WHERE id=:id", {"id": app_id})
    if not row:
        raise HTTPException(404, "application not found")
    atts = await rt.db.fetch_all("SELECT * FROM attachments WHERE application_id=:a ORDER BY created_at, attachment_id", {"a": app_id})
    rr = await rt.db.fetch_all("SELECT * FROM rule_results WHERE application_id=:a AND run_no=(SELECT coalesce(max(run_no),0) FROM rule_results "
                               "WHERE application_id=:a) ORDER BY id", {"a": app_id})
    tasks = await rt.db.fetch_all("SELECT * FROM officer_tasks WHERE application_id=:a ORDER BY created_at", {"a": app_id})
    actions = await rt.db.fetch_all("SELECT * FROM officer_actions WHERE application_id=:a ORDER BY created_at", {"a": app_id})
    hooks = await rt.db.fetch_all("SELECT event_id, event_type, status, attempts, last_status, created_at, delivered_at FROM webhook_deliveries "
                                  "WHERE application_id=:a ORDER BY id", {"a": app_id})
    runs = await rt.db.fetch_val("SELECT coalesce(max(run_no),0) FROM rule_results WHERE application_id=:a", {"a": app_id})
    return {"application": row, "attachments": atts, "rule_results": rr, "officer_tasks": tasks, "officer_actions": actions,
            "webhooks": hooks, "runs": runs, "ledger": await ledger_verify(app_id), "decision": await decision_response(app_id)}


@dash.get("/applications/{app_id}/ledger")
async def ledger(app_id: uuid.UUID, _: Principal = Depends(READ)):
    rows = await rt.db.fetch_all("SELECT seq, entry_type, payload, prev_hash, hash, actor, created_at FROM evidence_ledger WHERE application_id=:a ORDER BY seq",
                                 {"a": app_id})
    return {"verification": await ledger_verify(app_id), "entries": rows}


_DI_GRAPH: dict = {}


@dash.get("/applications/{app_id}/trace")
async def application_trace(app_id: uuid.UUID, _: Principal = Depends(READ)):
    row = await rt.db.fetch_one("SELECT trace_id FROM applications WHERE id=:id", {"id": app_id})
    if not row:
        raise HTTPException(404, "application not found")
    spans = await rt.db.fetch_all(
        "SELECT span_id, trace_id, parent_id, service, name, kind, status, application_id, document_id, started_at, ended_at, duration_ms, "
        "attributes, input, output, events, error FROM telemetry.spans WHERE application_id=:a OR trace_id=:t ORDER BY started_at LIMIT 5000",
        {"a": str(app_id), "t": row["trace_id"] or "-"})
    if not _DI_GRAPH:
        try:
            _DI_GRAPH.update(await services()["docintel"].get("/v1/pipeline", trace=False))
        except Exception:  # noqa: BLE001
            pass
    return {"trace_id": row["trace_id"], "graphs": {"adjudication": GRAPH.describe(), "document_intelligence": _DI_GRAPH or None}, "spans": spans}


@dash.get("/traces")
async def traces(limit: int = 100, kind: str | None = None, service: str | None = None, status: str | None = None, _: Principal = Depends(READ)):
    return await rt.db.fetch_all(
        """SELECT span_id, trace_id, service, name, kind, status, application_id, document_id, started_at, duration_ms, error
           FROM telemetry.spans WHERE (CAST(:k AS text) IS NULL OR kind=:k) AND (CAST(:s AS text) IS NULL OR service=:s)
             AND (CAST(:st AS text) IS NULL OR status=:st) ORDER BY started_at DESC LIMIT :l""",
        {"k": kind, "s": service, "st": status, "l": min(limit, 1000)})


@dash.get("/traces/{trace_id}")
async def trace(trace_id: str, _: Principal = Depends(READ)):
    return await rt.db.fetch_all("SELECT * FROM telemetry.spans WHERE trace_id=:t ORDER BY started_at", {"t": trace_id})


@dash.get("/pipeline")
async def pipeline(_: Principal = Depends(READ)):
    return GRAPH.describe()


@dash.get("/audit")
async def audit_events(limit: int = 200, entity_type: str | None = None, entity_id: str | None = None, actor: str | None = None,
                       action: str | None = None, _: Principal = Depends(rt.require(roles=["admin", "reviewer", "approver"]))):
    return await rt.db.fetch_all(
        """SELECT id, ts, service, actor, actor_type, action, entity_type, entity_id, details, ip, trace_id, hash FROM telemetry.audit_events
           WHERE (CAST(:et AS text) IS NULL OR entity_type=:et) AND (CAST(:ei AS text) IS NULL OR entity_id=:ei)
             AND (CAST(:a AS text) IS NULL OR actor=:a) AND (CAST(:ac AS text) IS NULL OR action LIKE :ac || '%')
           ORDER BY id DESC LIMIT :l""", {"et": entity_type, "ei": entity_id, "a": actor, "ac": action, "l": min(limit, 2000)})


@dash.get("/audit/verify")
async def audit_verify(_: Principal = Depends(rt.require(roles=["admin", "reviewer"]))):
    return await audit.verify_chain()


for path, fn in analytics.ROUTES:
    dash.add_api_route(path, analytics.bind(fn, rt), methods=["GET"], dependencies=[Depends(READ)], tags=["analytics"])


async def _job_adjudicate(job: dict) -> None:
    await process_application(uuid.UUID(job["application_id"]))


async def _startup() -> None:
    await audit.init()
    await jobs.init()
    jobs.register("adjudicate", _job_adjudicate, concurrency=S.worker_concurrency)
    jobs.register("webhook", deliver_webhook, concurrency=2)
    jobs.register("outbound", outbound_push, concurrency=1)
    await jobs.start()


async def _shutdown() -> None:
    await jobs.stop()


app = create_app(rt, "UAQ IDP · Adjudication Service", routers=[api, officer, dash], on_startup=[_startup], on_shutdown=[_shutdown],
                 description=__doc__ or "")
