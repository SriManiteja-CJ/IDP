"""document-intelligence - validates and extracts documents (service 2 of the platform).

Usable standalone (POST /v1/analyze, playground uploads) or by the adjudication service for
every application attachment. Each document runs through the agent graph in ``agents.py``;
every agent, tool and model call is traced, and the full analysis is persisted with the
rendered page images used by the dashboard for evidence highlighting.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time
import uuid
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from idp_common.agents import AgentContext
from idp_common.config import BaseServiceSettings
from idp_common.db import Json
from idp_common.llm import LLMClient, LLMUnavailable
from idp_common.security import Principal
from idp_common.service import ServiceRuntime, create_app
from idp_common.storage import ObjectStore

from .agents import build_graph
from .engines import pages as pg
from .engines.classify import cosine


class Settings(BaseServiceSettings):
    service_name: str = "document-intelligence"
    db_schema: str = "docintel"
    vlm_enabled: bool = True
    semantic_classification: bool = True
    clamav_host: str = ""
    clamav_port: int = 3310
    store_page_images: bool = True
    max_pages: int = 12
    storage_encryption_key: str = ""
    analysis_concurrency: int = 4


@lru_cache
def settings() -> Settings:
    return Settings()


S = settings()
ROOT = Path(__file__).resolve().parents[1]
rt = ServiceRuntime(S, migrations_dir=ROOT / "migrations", token_scope="sdf:read llm:invoke registers:read")
router = APIRouter(prefix="/v1", tags=["document-intelligence"])
GRAPH = build_graph()
STATE: dict = {"library": [], "library_at": 0.0, "release": None, "store": None}
SEM = asyncio.Semaphore(S.analysis_concurrency)

ANALYZE = rt.require(scopes=["docintel:analyze"], roles=["admin", "approver", "sdf_author"])
READ = rt.require(scopes=["docintel:analyze"], roles=["admin", "approver", "reviewer", "sdf_author"])


def store() -> ObjectStore:
    if STATE["store"] is None:
        STATE["store"] = ObjectStore(S.storage_backend, S.storage_fs_root, S.s3_bucket,
                                     {"endpoint": S.s3_endpoint, "access_key": S.s3_access_key, "secret_key": S.s3_secret_key,
                                      "secure": S.s3_secure}, S.storage_encryption_key or None)
    return STATE["store"]


def llm() -> LLMClient | None:
    if not S.vlm_enabled:
        return None
    return LLMClient(rt.client("llm", S.llm_gateway_url, timeout=300), rt.tracer)


async def library(force: bool = False) -> list[dict]:
    if STATE["library"] and not force and time.time() - STATE["library_at"] < 300:
        return STATE["library"]
    try:
        r = await rt.client("sdf", S.sdf_registry_url).get("/v1/catalog/doc-types", trace=False)
        STATE["library"], STATE["release"], STATE["library_at"] = r["doc_types"], r["release"], time.time()
    except Exception as e:  # noqa: BLE001
        if not STATE["library"]:
            raise HTTPException(503, f"document-type library unavailable: {e}")
    return STATE["library"]


# --------------------------------------------------------------------------- RAG over the document library
def _dt_content(d: dict) -> str:
    return " | ".join([d["doc_type_id"], d.get("name_en", ""), d.get("name_ar", ""), d.get("accepted_issuers", ""),
                       " ".join(d.get("keywords", [])), " ".join(f["name"].replace("_", " ") for f in d.get("fields", []))])


async def refresh_embeddings() -> int:
    lib = await library()
    client = llm() or LLMClient(rt.client("llm", S.llm_gateway_url, timeout=300), rt.tracer)
    existing = {r["doc_type_id"]: r["content_hash"] for r in await rt.db.fetch_all("SELECT doc_type_id, content_hash FROM doc_type_embeddings")}
    todo = [(d["doc_type_id"], _dt_content(d)) for d in lib]
    todo = [(i, c) for i, c in todo if existing.get(i) != hashlib.sha256(c.encode()).hexdigest()]
    for k in range(0, len(todo), 32):
        chunk = todo[k : k + 32]
        vecs = await client.embed([c for _, c in chunk], purpose="docintel.embed_library")
        for (i, c), v in zip(chunk, vecs):
            emb = "[" + ",".join(f"{x:.6f}" for x in v) + "]" if rt.db.vector_enabled else v
            cast = "CAST(:e AS vector)" if rt.db.vector_enabled else ":e"
            await rt.db.execute(
                f"INSERT INTO doc_type_embeddings(doc_type_id, content, content_hash, embedding) VALUES (:i,:c,:h,{cast}) "
                "ON CONFLICT (doc_type_id) DO UPDATE SET content=EXCLUDED.content, content_hash=EXCLUDED.content_hash, "
                "embedding=EXCLUDED.embedding, updated_at=now()",
                {"i": i, "c": c, "h": hashlib.sha256(c.encode()).hexdigest(), "e": emb})
    return len(todo)


async def semantic_search(text: str, k: int = 8) -> dict[str, float]:
    client = llm()
    if client is None:
        return {}
    try:
        [q] = await client.embed([text], purpose="docintel.embed_query")
    except LLMUnavailable:
        return {}
    if rt.db.vector_enabled:
        rows = await rt.db.fetch_all(
            "SELECT doc_type_id, 1 - (embedding <=> CAST(:q AS vector)) AS sim FROM doc_type_embeddings "
            "ORDER BY embedding <=> CAST(:q AS vector) LIMIT :k", {"q": "[" + ",".join(f"{x:.6f}" for x in q) + "]", "k": k})
        return {r["doc_type_id"]: float(r["sim"]) for r in rows}
    rows = await rt.db.fetch_all("SELECT doc_type_id, embedding FROM doc_type_embeddings")
    sims = sorted(((r["doc_type_id"], cosine(q, list(r["embedding"]))) for r in rows), key=lambda x: -x[1])[:k]
    return dict(sims)


# --------------------------------------------------------------------------- analysis
class AnalyzeIn(BaseModel):
    attachment_id: str | None = None
    application_id: str | None = None
    slot_role: str | None = None
    file_name: str = "document"
    mime_type: str | None = None
    storage_uri: str | None = None
    content_base64: str | None = None
    expected_doc_type: str | None = None
    accepted_doc_types: list[str] = Field(default_factory=list)
    candidate_doc_types: list[str] = Field(default_factory=list)
    extra_fields: list[str] = Field(default_factory=list, description="fields used by service rules in addition to the type's fields")
    allowed_formats: list[str] | None = None
    params: dict = Field(default_factory=dict)


async def analyze(req: AnalyzeIn, data: bytes, principal: Principal) -> dict:
    lib = await library()
    aid = uuid.uuid4()
    p = req.params or {}
    t0 = time.perf_counter()
    await rt.db.execute(
        "INSERT INTO analyses(id, attachment_id, application_id, slot_role, file_name, expected_doc_type, storage_uri, requested_by) "
        "VALUES (:id,:a,:app,:r,:f,:e,:u,:by)",
        {"id": aid, "a": req.attachment_id, "app": req.application_id, "r": req.slot_role, "f": req.file_name,
         "e": req.expected_doc_type, "u": req.storage_uri, "by": principal.client_id or principal.sub})
    state = {
        "analysis_id": str(aid), "data": data, "file_name": req.file_name, "mime_type": req.mime_type,
        "expected_doc_type": req.expected_doc_type, "accepted_doc_types": req.accepted_doc_types,
        "candidate_doc_types": req.candidate_doc_types, "extra_fields": req.extra_fields,
        "allowed_formats": req.allowed_formats or p.get("P14") or ["PDF", "JPG", "JPEG", "PNG", "DOC", "DOCX"],
        "max_file_size_mb": p.get("P13", 10), "min_scan_dpi": p.get("P15", 200),
        "conf_classification": p.get("P01", 0.85), "conf_extraction": p.get("P02", 0.85),
        "library": lib, "llm": llm(), "semantic_search": semantic_search if S.semantic_classification else None,
        "integration": rt.client("integration", S.integration_url, timeout=20),
        "clamd_host": S.clamav_host or None, "clamd_port": S.clamav_port, "max_pages": S.max_pages,
        "store": store(), "store_pages": S.store_page_images,
        "result": {"analysis_id": str(aid), "attachment_id": req.attachment_id, "slot_role": req.slot_role},
    }
    ctx = AgentContext(rt.tracer, state)
    async with SEM:
        async with rt.tracer.span("document.analyze", kind="graph", application_id=req.application_id, document_id=req.attachment_id,
                                  attributes={"file_name": req.file_name, "expected_doc_type": req.expected_doc_type,
                                              "slot_role": req.slot_role, "analysis_id": str(aid)}) as root:
            runs = await GRAPH.run(ctx)
            trace_id = root.trace_id
    res = state["result"]
    res["agents"] = {k: {"status": v.status, "duration_ms": v.duration_ms, "summary": v.summary, "error": v.error, "span_id": v.span_id}
                     for k, v in runs.items()}
    res["model_versions"] = {"pipeline": "docintel-1.0", "ocr": f"tesseract({pg.tesseract_langs()})" if pg.ocr_available() else "pdf-text-only",
                             "vlm": "llm-gateway" if S.vlm_enabled else "disabled", "library_release": STATE["release"]}
    res["processing_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    res["trace_id"] = trace_id
    failed = [k for k, v in runs.items() if v.status == "error" and k in ("intake", "preprocess", "ocr", "classify", "extract", "assemble")]
    status = "done" if not failed else ("rejected" if runs["intake"].status == "error" else "error")
    res["status"] = status
    cls = res.get("classification") or {}
    await rt.db.execute(
        "UPDATE analyses SET status=:s, result=CAST(:r AS jsonb), doc_type_id=:d, classification_confidence=:c, format=:fmt, "
        "size_bytes=:sz, sha256=:sha, processing_ms=:ms, trace_id=:t, error=:err WHERE id=:id",
        {"s": status, "r": Json(res), "d": cls.get("doc_type_id"), "c": cls.get("confidence"),
         "fmt": (res.get("file") or {}).get("format"), "sz": (res.get("file") or {}).get("size_bytes"),
         "sha": (res.get("file") or {}).get("sha256"), "ms": res["processing_ms"], "t": trace_id,
         "err": "; ".join(f"{k}: {runs[k].error or runs[k].summary}" for k in failed) or None, "id": aid})
    return res


async def load_bytes(req: AnalyzeIn) -> bytes:
    if req.content_base64:
        return base64.b64decode(req.content_base64)
    if req.storage_uri:
        try:
            return await store().get(req.storage_uri)
        except FileNotFoundError:
            raise HTTPException(404, f"object not found: {req.storage_uri}")
    raise HTTPException(422, "content_base64 or storage_uri required")


@router.post("/analyze")
async def analyze_json(req: AnalyzeIn, p: Principal = Depends(ANALYZE)):
    return await analyze(req, await load_bytes(req), p)


@router.post("/analyze/upload")
async def analyze_upload(file: UploadFile = File(...), expected_doc_type: str | None = Form(None),
                         slot_role: str | None = Form(None), p: Principal = Depends(ANALYZE)):
    data = await file.read()
    req = AnalyzeIn(file_name=file.filename or "upload", mime_type=file.content_type, expected_doc_type=expected_doc_type or None,
                    slot_role=slot_role, attachment_id=f"PLAYGROUND-{uuid.uuid4().hex[:8]}")
    return await analyze(req, data, p)


@router.get("/analyses")
async def list_analyses(limit: int = 50, application_id: str | None = None, _: Principal = Depends(READ)):
    q = ("SELECT id, attachment_id, application_id, slot_role, file_name, format, expected_doc_type, doc_type_id, "
         "classification_confidence, status, processing_ms, trace_id, created_at FROM analyses ")
    if application_id:
        return await rt.db.fetch_all(q + "WHERE application_id=:a ORDER BY created_at", {"a": application_id})
    return await rt.db.fetch_all(q + "ORDER BY created_at DESC LIMIT :l", {"l": min(limit, 500)})


@router.get("/analyses/{analysis_id}")
async def get_analysis(analysis_id: uuid.UUID, _: Principal = Depends(READ)):
    row = await rt.db.fetch_one("SELECT * FROM analyses WHERE id=:id", {"id": analysis_id})
    if not row:
        raise HTTPException(404, "analysis not found")
    return row


@router.get("/analyses/{analysis_id}/pages/{n}")
async def page_image(analysis_id: uuid.UUID, n: int, _: Principal = Depends(READ)):
    row = await rt.db.fetch_one("SELECT result FROM analyses WHERE id=:id", {"id": analysis_id})
    if not row or not row["result"]:
        raise HTTPException(404, "analysis not found")
    uris = row["result"].get("page_images") or []
    if n < 1 or n > len(uris):
        raise HTTPException(404, "page not stored")
    return Response(await store().get(uris[n - 1]), media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


class FeedbackIn(BaseModel):
    kind: str  # doc_type | field
    field: str | None = None
    corrected: object = None
    correct: bool


@router.post("/analyses/{analysis_id}/feedback")
async def feedback(analysis_id: uuid.UUID, body: FeedbackIn, p: Principal = Depends(ANALYZE)):
    row = await rt.db.fetch_one("SELECT result FROM analyses WHERE id=:id", {"id": analysis_id})
    if not row:
        raise HTTPException(404, "analysis not found")
    res = row["result"] or {}
    predicted = res.get("classification", {}).get("doc_type_id") if body.kind == "doc_type" else \
        res.get("extraction", {}).get("fields", {}).get(body.field or "", {}).get("value")
    await rt.db.execute(
        "INSERT INTO feedback(analysis_id, kind, field, predicted, corrected, correct, given_by) "
        "VALUES (:a,:k,:f,CAST(:p AS jsonb),CAST(:c AS jsonb),:ok,:by)",
        {"a": analysis_id, "k": body.kind, "f": body.field, "p": json.dumps(predicted, default=str),
         "c": json.dumps(body.corrected, default=str), "ok": body.correct, "by": p.actor()})
    return {"ok": True}


@router.get("/pipeline")
async def pipeline(_: Principal = Depends(READ)):
    return GRAPH.describe()


@router.get("/stats")
async def stats(hours: int = 24 * 30, _: Principal = Depends(READ)):
    agg = await rt.db.fetch_one(
        """SELECT count(*) AS documents, avg(processing_ms) AS avg_ms,
                  percentile_cont(0.95) WITHIN GROUP (ORDER BY processing_ms) AS p95_ms,
                  avg(classification_confidence) AS avg_classification_conf,
                  sum(CASE WHEN status='done' THEN 1 ELSE 0 END) AS done,
                  sum(CASE WHEN status<>'done' THEN 1 ELSE 0 END) AS failed
           FROM analyses WHERE created_at > now() - make_interval(hours => :h)""", {"h": hours})
    by_type = await rt.db.fetch_all(
        """SELECT doc_type_id, count(*) AS n, avg(classification_confidence) AS avg_conf, avg(processing_ms) AS avg_ms,
                  sum(CASE WHEN expected_doc_type IS NOT NULL AND expected_doc_type<>doc_type_id THEN 1 ELSE 0 END) AS mismatches
           FROM analyses WHERE created_at > now() - make_interval(hours => :h) AND doc_type_id IS NOT NULL
           GROUP BY doc_type_id ORDER BY n DESC LIMIT 40""", {"h": hours})
    fb = await rt.db.fetch_all(
        "SELECT kind, count(*) AS n, avg(CASE WHEN correct THEN 1.0 ELSE 0.0 END) AS accuracy FROM feedback GROUP BY kind")
    return {"hours": hours, "summary": agg, "by_doc_type": by_type, "feedback_accuracy": fb}


@router.post("/library/refresh")
async def library_refresh(_: Principal = Depends(rt.require(roles=["admin", "sdf_author"]))):
    await library(force=True)
    n = await refresh_embeddings()
    return {"doc_types": len(STATE["library"]), "embedded": n, "release": STATE["release"]}


async def _startup() -> None:
    async def warm():
        for _ in range(30):
            try:
                await library(force=True)
                if S.semantic_classification:
                    await refresh_embeddings()
                return
            except Exception:  # noqa: BLE001
                await asyncio.sleep(5)

    asyncio.create_task(warm())


app = create_app(rt, "UAQ IDP · Document Intelligence", routers=[router], on_startup=[_startup], description=__doc__ or "")
