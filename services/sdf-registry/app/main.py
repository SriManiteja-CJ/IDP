"""sdf-registry - versioned Service Definition File (SDF) management (BRD 10, FR-014).

New services, document types, rules, parameters, reference lists and error codes are added
as data. Changes are made in a draft release, submitted, approved by an administrator and
take effect from the release's effective date - no code changes or redeployments.
"""
from __future__ import annotations

import datetime as dt
import os
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from idp_common.agents import AgentContext
from idp_common.audit import AuditLog
from idp_common.config import BaseServiceSettings
from idp_common.dsl import function_catalog
from idp_common.llm import LLMClient
from idp_common.security import Principal
from idp_common.service import ServiceRuntime, create_app

from .compiler import RuleCompilerAgent, validate_expression
from .models import KEY_FIELD, KINDS, validate_entity
from .store import Store

def _find_repo_root() -> Path:
    p = Path(__file__).resolve().parent
    for parent in [p, *p.parents]:
        if (parent / "sdf").is_dir():
            return parent
    return Path("/app")


REPO_ROOT = _find_repo_root()
ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseServiceSettings):
    service_name: str = "sdf-registry"
    db_schema: str = "sdf"
    sdf_seed_dir: str = str(REPO_ROOT / "sdf" / "seed")
    sdf_expressions_dir: str = str(REPO_ROOT / "sdf" / "expressions")


@lru_cache
def settings() -> Settings:
    return Settings()


S = settings()
rt = ServiceRuntime(S, migrations_dir=ROOT / "migrations", token_scope="llm:invoke")
store = Store(rt.db)
audit = AuditLog(rt.db, S.service_name)
router = APIRouter(prefix="/v1", tags=["sdf"])

READ = rt.require(scopes=["sdf:read"], roles=["admin", "approver", "reviewer", "sdf_author"])
WRITE = rt.require(scopes=["sdf:write"], roles=["admin", "sdf_author"])
ADMIN = rt.require(roles=["admin"])


async def _release_or_404(version: str) -> dict:
    if version in ("current", "effective"):
        rel = await store.effective_release()
    else:
        rel = await store.release(version)
    if not rel:
        raise HTTPException(404, f"release {version} not found")
    return rel


# --------------------------------------------------------------------------- releases
@router.get("/releases")
async def list_releases(_: Principal = Depends(READ)):
    return await store.releases()


class CloneIn(BaseModel):
    from_version: str
    version: str
    notes: str = ""


@router.post("/releases", status_code=201)
async def create_release(body: CloneIn, request: Request, p: Principal = Depends(WRITE)):
    try:
        row = await store.clone(body.from_version, body.version, p.actor(), body.notes)
    except KeyError:
        raise HTTPException(404, f"release {body.from_version} not found")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(409, f"cannot create release: {e}")
    await audit.record(p.actor(), "sdf.release.create", "sdf_release", body.version, {"from": body.from_version}, ip=AuditLog.ip_of(request))
    return row


@router.get("/releases/{version}")
async def get_release(version: str, _: Principal = Depends(READ)):
    rel = await _release_or_404(version)
    counts = await rt.db.fetch_all("SELECT kind, count(*) AS n FROM entities WHERE release_id=:r GROUP BY kind", {"r": rel["id"]})
    return {**rel, "counts": {c["kind"]: c["n"] for c in counts}}


class StatusIn(BaseModel):
    status: str
    effective_from: dt.datetime | None = None
    comment: str = ""


@router.post("/releases/{version}/status")
async def change_status(version: str, body: StatusIn, request: Request, p: Principal = Depends(WRITE)):
    if body.status in ("approved", "retired") and not p.is_admin:
        raise HTTPException(403, "publishing requires the administrator role (BRD 5.8)")
    try:
        row = await store.set_status(version, body.status, p.actor(), body.effective_from)
    except KeyError:
        raise HTTPException(404, "release not found")
    except ValueError as e:
        raise HTTPException(409, str(e))
    await audit.record(p.actor(), f"sdf.release.{body.status}", "sdf_release", version,
                       {"effective_from": body.effective_from, "comment": body.comment}, ip=AuditLog.ip_of(request))
    return row


@router.get("/releases/{version}/diff")
async def diff(version: str, against: str | None = None, _: Principal = Depends(READ)):
    rel = await _release_or_404(version)
    base = await _release_or_404(against) if against else (
        await rt.db.fetch_one("SELECT * FROM releases WHERE id=:id", {"id": rel["parent_id"]}) if rel["parent_id"] else None)
    if not base:
        return {"base": None, "changes": []}
    rows = await rt.db.fetch_all(
        """SELECT coalesce(a.kind,b.kind) AS kind, coalesce(a.key,b.key) AS key,
                  CASE WHEN b.key IS NULL THEN 'added' WHEN a.key IS NULL THEN 'removed' ELSE 'changed' END AS change,
                  a.version AS new_version, b.version AS old_version
           FROM (SELECT * FROM entities WHERE release_id=:new) a
           FULL OUTER JOIN (SELECT * FROM entities WHERE release_id=:old) b ON a.kind=b.kind AND a.key=b.key
           WHERE a.hash IS DISTINCT FROM b.hash ORDER BY 1,2""", {"new": rel["id"], "old": base["id"]})
    return {"base": base["version"], "changes": rows}


@router.get("/releases/{version}/export")
async def export_release(version: str, _: Principal = Depends(READ)):
    rel = await _release_or_404(version)
    out = {"meta": {"sdf_version": rel["version"], "status": rel["status"], "effective_from": rel["effective_from"]}}
    for k in KINDS:
        out[k + "s"] = [e["body"] for e in await store.entities(rel["id"], k)]
    return out


@router.post("/releases/{version}/import")
async def import_release(version: str, request: Request, payload: dict = Body(...), p: Principal = Depends(WRITE)):
    rel = await _release_or_404(version)
    results = {"ok": 0, "unchanged": 0, "errors": []}
    for k in KINDS:
        for body in payload.get(k + "s", []):
            try:
                r = await store.upsert(rel, k, body, p.actor(), check_refs=(k == "service"))
                results["unchanged" if r.get("unchanged") else "ok"] += 1
            except PermissionError as e:
                raise HTTPException(409, str(e))
            except Exception as e:  # noqa: BLE001
                results["errors"].append({"kind": k, "key": body.get(KEY_FIELD[k]), "error": str(e)[:500]})
    await audit.record(p.actor(), "sdf.release.import", "sdf_release", version, {"ok": results["ok"], "errors": len(results["errors"])},
                       ip=AuditLog.ip_of(request))
    return results


# --------------------------------------------------------------------------- entities
def _summary(kind: str, body: dict) -> dict:
    if kind == "service":
        rules = body.get("rules", [])
        return {k: body.get(k) for k in ("service_id", "name_en", "name_ar", "department", "group", "ai_level", "stp_eligible",
                                         "applicant_types", "requires_fines_clearance", "active")} | {
            "documents": len(body.get("documents", [])), "rules": len(rules),
            "rules_dsl": sum(1 for r in rules if r.get("expression")), "app_fields": len(body.get("application_data", []))}
    return body


@router.get("/releases/{version}/{kind}")
async def list_entities(version: str, kind: str, q: str | None = None, department: str | None = None, full: bool = False,
                        _: Principal = Depends(READ)):
    if kind not in KINDS:
        raise HTTPException(404, "unknown kind")
    rel = await _release_or_404(version)
    rows = await store.entities(rel["id"], kind)
    out = []
    for r in rows:
        b = r["body"]
        if department and b.get("department") != department:
            continue
        if q and q.lower() not in str(b).lower():
            continue
        item = b if full else _summary(kind, b)
        out.append({**item, "_version": r["version"], "_updated_by": r["updated_by"], "_updated_at": r["updated_at"]})
    return out


@router.get("/releases/{version}/{kind}/{key}")
async def get_entity(version: str, kind: str, key: str, _: Principal = Depends(READ)):
    rel = await _release_or_404(version)
    e = await store.entity(rel["id"], kind, key)
    if not e:
        raise HTTPException(404, f"{kind} {key} not found in {rel['version']}")
    return {**e["body"], "_version": e["version"], "_updated_by": e["updated_by"], "_updated_at": e["updated_at"], "_release": rel["version"]}


@router.put("/releases/{version}/{kind}/{key}")
async def put_entity(version: str, kind: str, key: str, body: dict, request: Request, p: Principal = Depends(WRITE)):
    if kind not in KINDS:
        raise HTTPException(404, "unknown kind")
    body = {k: v for k, v in body.items() if not k.startswith("_")}
    body[KEY_FIELD[kind]] = key
    rel = await _release_or_404(version)
    try:
        res = await store.upsert(rel, kind, body, p.actor())
    except PermissionError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))
    await audit.record(p.actor(), f"sdf.{kind}.save", kind, key, {"release": rel["version"], "version": res["version"]},
                       ip=AuditLog.ip_of(request))
    return res


@router.delete("/releases/{version}/{kind}/{key}")
async def delete_entity(version: str, kind: str, key: str, request: Request, p: Principal = Depends(WRITE)):
    rel = await _release_or_404(version)
    try:
        ok = await store.delete(rel, kind, key, p.actor())
    except PermissionError as e:
        raise HTTPException(409, str(e))
    if not ok:
        raise HTTPException(404, "not found")
    await audit.record(p.actor(), f"sdf.{kind}.delete", kind, key, {"release": rel["version"]}, ip=AuditLog.ip_of(request))
    return {"deleted": key}


@router.get("/history/{kind}/{key}")
async def history(kind: str, key: str, _: Principal = Depends(READ)):
    return await rt.db.fetch_all(
        "SELECT h.id, r.version AS release, h.version, h.change_type, h.changed_by, h.changed_at FROM entity_history h "
        "JOIN releases r ON r.id=h.release_id WHERE h.kind=:k AND h.key=:key ORDER BY h.changed_at DESC", {"k": kind, "key": key})


# --------------------------------------------------------------------------- resolution / catalog
@router.get("/resolve")
async def resolve(service_id: str, at: dt.datetime | None = None, version: str | None = None, _: Principal = Depends(READ)):
    try:
        return await store.resolve(service_id, at, version)
    except LookupError as e:
        raise HTTPException(409, str(e))
    except KeyError:
        raise HTTPException(404, f"service {service_id} not defined in the effective SDF release")


@router.get("/catalog/doc-types")
async def catalog_doc_types(_: Principal = Depends(READ)):
    rel = await store.effective_release()
    if not rel:
        return {"release": None, "doc_types": []}
    return {"release": rel["version"], "doc_types": [e["body"] for e in await store.entities(rel["id"], "doc_type")]}


@router.get("/stats")
async def stats(_: Principal = Depends(READ)):
    rel = await store.effective_release()
    if not rel:
        return {}
    svcs = [e["body"] for e in await store.entities(rel["id"], "service")]
    rules = [r for s in svcs for r in s["rules"]]
    by_dept: dict = {}
    for s in svcs:
        d = by_dept.setdefault(s["department"], {"services": 0, "rules": 0, "rules_dsl": 0, "documents": 0, "stp": 0})
        d["services"] += 1
        d["rules"] += len(s["rules"])
        d["rules_dsl"] += sum(1 for r in s["rules"] if r.get("expression"))
        d["documents"] += len(s["documents"])
        d["stp"] += 1 if s["stp_eligible"] == "Yes" else 0
    return {"release": rel["version"], "services": len(svcs), "rules": len(rules), "rules_dsl": sum(1 for r in rules if r.get("expression")),
            "documents": sum(len(s["documents"]) for s in svcs), "by_department": by_dept,
            "ai_levels": {lvl: sum(1 for s in svcs if s["ai_level"] == lvl) for lvl in {s["ai_level"] for s in svcs}}}


# --------------------------------------------------------------------------- authoring tools
@router.get("/dsl/functions")
async def dsl_functions(_: Principal = Depends(READ)):
    return function_catalog()


async def _authoring_context(service_id: str, version: str) -> tuple[dict, dict]:
    rel = await _release_or_404(version)
    svc = await store.entity(rel["id"], "service", service_id)
    if not svc:
        raise HTTPException(404, "service not found")
    s = svc["body"]
    dts = {e["key"]: e["body"] for e in await store.entities(rel["id"], "doc_type")}
    params = await store.entities(rel["id"], "parameter")
    lists = await store.entities(rel["id"], "list")
    roles = {d["role"]: [f["name"] for f in dts.get(d["doc_type_id"], {}).get("fields", [])] for d in s["documents"]}
    return s, {
        "roles": roles,
        "app_fields": [a["key"] for a in s["application_data"]],
        "params": [p["key"] for p in params],
        "param_names": {p["key"]: f"{p['body']['name']}={p['body']['value']}" for p in params},
        "lists": [li["key"] for li in lists],
        "list_names": {li["key"]: li["body"]["name"] for li in lists},
    }


class ValidateIn(BaseModel):
    expression: str
    service_id: str | None = None
    version: str = "current"


@router.post("/dsl/validate")
async def dsl_validate(body: ValidateIn, _: Principal = Depends(READ)):
    ctx = {"roles": {}, "app_fields": [], "params": [], "lists": []}
    if body.service_id:
        _, ctx = await _authoring_context(body.service_id, body.version)
    else:
        rel = await store.effective_release()
        ctx["params"] = [p["key"] for p in await store.entities(rel["id"], "parameter")]
        ctx["lists"] = [li["key"] for li in await store.entities(rel["id"], "list")]
    return validate_expression(body.expression, ctx)


class CompileIn(BaseModel):
    service_id: str
    rule_id: str | None = None
    condition: str | None = None
    version: str = "current"


@router.post("/rule-compiler")
async def rule_compiler(body: CompileIn, request: Request, p: Principal = Depends(WRITE)):
    s, actx = await _authoring_context(body.service_id, body.version)
    rule = next((r for r in s["rules"] if r["rule_id"] == body.rule_id), None) if body.rule_id else None
    condition = body.condition or (rule or {}).get("condition")
    if not condition:
        raise HTTPException(422, "rule_id or condition required")
    llm = LLMClient(rt.client("llm", S.llm_gateway_url, timeout=90), rt.tracer) if rt.tokens or S.auth_disabled else None
    ctx = AgentContext(rt.tracer, {"condition": condition, "authoring_context": actx, "rule_id": body.rule_id,
                                   "class": (rule or {}).get("class"), "on_fail": (rule or {}).get("on_fail")})
    async with rt.tracer.span("agent.rule_compiler", kind="agent", new_trace=True,
                              attributes={"service_id": body.service_id, "rule_id": body.rule_id}):
        await RuleCompilerAgent(llm).run(ctx)
    res = ctx.state["result"]
    await rt.db.execute(
        "INSERT INTO rule_proposals(service_id, rule_id, condition, expression, valid, validation, method, rationale, created_by) "
        "VALUES (:s,:r,:c,:e,:v,CAST(:val AS jsonb),:m,:ra,:a)",
        {"s": body.service_id, "r": body.rule_id or "-", "c": condition, "e": res["candidate"], "v": bool(res["expression"]),
         "val": res["validation"], "m": res["method"], "ra": res["rationale"], "a": p.actor()})
    return res


async def _startup() -> None:
    await audit.init()
    seed_dir, expr_dir = Path(S.sdf_seed_dir), Path(S.sdf_expressions_dir)
    if seed_dir.exists() and os.environ.get("SDF_SKIP_SEED", "false").lower() != "true":
        v = await store.seed_if_empty(seed_dir, expr_dir)
        if v:
            await audit.record("seed", "sdf.release.seed", "sdf_release", v, {"source": str(seed_dir)}, actor_type="system")


app = create_app(rt, "UAQ IDP · SDF Registry", routers=[router], on_startup=[_startup], description=__doc__ or "")
