"""llm-gateway - single OpenAI-compatible entry point for every model call in the platform.

Routes to the active provider (local Qwen on vLLM / cloud / anthropic / mock), enforces the
data-residency policy (cloud providers only when ALLOW_CLOUD=true), logs usage per call and
exposes provider health and switching for administrators.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from idp_common.audit import AuditLog
from idp_common.config import BaseServiceSettings
from idp_common.security import Principal
from idp_common.service import ServiceRuntime, create_app
from idp_common.tracing import Tracer

from .providers import (AnthropicProvider, MockProvider, OpenAICompatProvider, Provider, ProviderError, has_images,
                        image_bytes, now_ms)


class Settings(BaseServiceSettings):
    service_name: str = "llm-gateway"
    db_schema: str = "llm"
    llm_provider: str = "local"  # local | cloud | anthropic | mock
    llm_fallback: str = ""        # optional provider used when the active one fails (e.g. mock in dev)
    allow_cloud: bool = False     # data residency: production keeps this false (BRD 14.2)

    local_base_url: str = "http://vllm:8000/v1"
    local_model: str = "Qwen/Qwen2.5-VL-32B-Instruct"
    local_api_key: str = "local-vllm-key"
    local_embed_base_url: str = "http://embeddings:80/v1"
    local_embed_model: str = "BAAI/bge-m3"

    cloud_base_url: str = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    cloud_model: str = "qwen-vl-max"
    cloud_api_key: str = ""
    cloud_embed_model: str = "text-embedding-v3"

    anthropic_api_key: str = ""
    anthropic_model: str = "claude-opus-5-5"

    embed_provider: str = "local"  # local | cloud | mock
    embed_dim: int = 1024
    request_timeout_s: float = 120


@lru_cache
def settings() -> Settings:
    return Settings()


S = settings()
rt = ServiceRuntime(S, migrations_dir=Path(__file__).resolve().parents[1] / "migrations")
audit = AuditLog(rt.db, S.service_name)
router = APIRouter(tags=["llm"])


def build_providers() -> dict[str, Provider]:
    p: dict[str, Provider] = {
        "local": OpenAICompatProvider({"base_url": S.local_base_url, "model": S.local_model, "api_key": S.local_api_key,
                                       "timeout_s": S.request_timeout_s}, "local", on_prem=True),
        "cloud": OpenAICompatProvider({"base_url": S.cloud_base_url, "model": S.cloud_model, "api_key": S.cloud_api_key,
                                       "embed_model": S.cloud_embed_model, "timeout_s": S.request_timeout_s}, "cloud", on_prem=False),
        "mock": MockProvider({"embed_dim": S.embed_dim}),
    }
    try:
        p["anthropic"] = AnthropicProvider({"api_key": S.anthropic_api_key, "model": S.anthropic_model, "timeout_s": S.request_timeout_s})
    except ImportError:
        pass
    p["local_embed"] = OpenAICompatProvider({"base_url": S.local_embed_base_url, "model": S.local_embed_model,
                                             "timeout_s": 60}, "local_embed", on_prem=True)
    return p


PROVIDERS = build_providers()
STATE = {"active": S.llm_provider, "embed": S.embed_provider, "fallback": S.llm_fallback}


def check_policy(name: str) -> None:
    prov = PROVIDERS.get(name)
    if prov is None:
        raise HTTPException(400, f"unknown provider {name}")
    if not prov.on_prem and not S.allow_cloud:
        raise HTTPException(403, f"provider '{name}' sends data outside the UAQ data centre; set ALLOW_CLOUD=true for testing")


async def log_call(**kw) -> None:
    await rt.db.execute(
        "INSERT INTO calls(provider, model, purpose, caller, trace_id, application_id, status, latency_ms, prompt_tokens, "
        "completion_tokens, has_images, error) VALUES (:provider,:model,:purpose,:caller,:trace_id,:application_id,:status,"
        ":latency_ms,:prompt_tokens,:completion_tokens,:has_images,:error)", kw)


@router.post("/v1/chat/completions")
async def chat(body: dict, request: Request, p: Principal = Depends(rt.require(scopes=["llm:invoke"], roles=["admin", "sdf_author"]))):
    name = body.get("provider") or STATE["active"]
    check_policy(name)
    meta = body.get("metadata") or {}
    bag = Tracer.baggage()
    chain = [name] + ([STATE["fallback"]] if STATE["fallback"] and STATE["fallback"] != name else [])
    last_err = None
    for prov_name in chain:
        prov = PROVIDERS[prov_name]
        t0 = now_ms()
        async with rt.tracer.span(f"provider.{prov_name}", kind="llm-provider",
                                  attributes={"provider": prov_name, "model": prov.model, "purpose": meta.get("purpose"),
                                              "images": has_images(body), "image_bytes": image_bytes(body)}) as sp:
            try:
                out = await prov.chat(body)
                lat = round(now_ms() - t0, 1)
                usage = out.get("usage") or {}
                sp.set(latency_ms=lat, prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"))
                await log_call(provider=prov_name, model=out.get("model") or prov.model, purpose=meta.get("purpose"),
                               caller=p.client_id or p.sub, trace_id=sp.trace_id, application_id=bag.get("application_id"),
                               status="ok", latency_ms=lat, prompt_tokens=usage.get("prompt_tokens"),
                               completion_tokens=usage.get("completion_tokens"), has_images=has_images(body), error=None)
                out["provider"] = prov_name
                out["latency_ms"] = lat
                return out
            except (ProviderError, Exception) as e:  # noqa: BLE001
                last_err = e
                sp.fail(str(e))
                await log_call(provider=prov_name, model=prov.model, purpose=meta.get("purpose"), caller=p.client_id or p.sub,
                               trace_id=sp.trace_id, application_id=bag.get("application_id"), status="error",
                               latency_ms=round(now_ms() - t0, 1), prompt_tokens=None, completion_tokens=None,
                               has_images=has_images(body), error=str(e)[:1000])
    raise HTTPException(503, f"LLM provider unavailable: {last_err}")


@router.post("/v1/embeddings")
async def embeddings(body: dict, p: Principal = Depends(rt.require(scopes=["llm:invoke"], roles=["admin", "sdf_author"]))):
    texts = body.get("input")
    texts = [texts] if isinstance(texts, str) else list(texts or [])
    name = STATE["embed"]
    prov = {"local": PROVIDERS["local_embed"], "cloud": PROVIDERS["cloud"], "mock": PROVIDERS["mock"]}.get(name)
    if prov is None:
        raise HTTPException(400, f"unknown embed provider {name}")
    if not prov.on_prem and not S.allow_cloud:
        raise HTTPException(403, "cloud embeddings disabled by data-residency policy")
    try:
        vecs = await prov.embed(texts)
    except Exception as e:  # noqa: BLE001
        if STATE["fallback"] == "mock":
            vecs = await PROVIDERS["mock"].embed(texts)
            name = "mock"
        else:
            raise HTTPException(503, f"embedding provider unavailable: {e}")
    vecs = [v[: S.embed_dim] + [0.0] * max(0, S.embed_dim - len(v)) for v in vecs]
    return {"object": "list", "provider": name, "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vecs)]}


@router.get("/v1/models")
async def models(_: Principal = Depends(rt.require(scopes=["llm:invoke"], roles=["admin", "reviewer", "approver", "sdf_author"]))):
    return {"object": "list", "data": [{"id": p.model, "provider": n, "on_prem": p.on_prem} for n, p in PROVIDERS.items()]}


@router.get("/v1/providers")
async def providers(_: Principal = Depends(rt.require(scopes=["llm:invoke"], roles=["admin", "reviewer", "approver", "sdf_author"]))):
    out = []
    for n, p in PROVIDERS.items():
        out.append({"name": n, "kind": p.kind, "model": p.model, "on_prem": p.on_prem,
                    "allowed": p.on_prem or S.allow_cloud, "active": n == STATE["active"], "health": await p.health()})
    return {"active": STATE["active"], "embed": STATE["embed"], "fallback": STATE["fallback"], "allow_cloud": S.allow_cloud,
            "providers": out}


class ActiveIn(BaseModel):
    provider: str
    embed_provider: str | None = None
    fallback: str | None = None


@router.put("/v1/providers/active")
async def set_active(body: ActiveIn, request: Request, p: Principal = Depends(rt.require(roles=["admin"]))):
    check_policy(body.provider)
    STATE["active"] = body.provider
    if body.embed_provider:
        STATE["embed"] = body.embed_provider
    if body.fallback is not None:
        STATE["fallback"] = body.fallback
    await rt.db.execute("INSERT INTO settings(key, value, updated_by) VALUES ('routing', CAST(:v AS jsonb), :u) "
                        "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()",
                        {"v": dict(STATE), "u": p.actor()})
    await audit.record(p.actor(), "llm.provider.switch", "llm_routing", "active", dict(STATE), ip=AuditLog.ip_of(request))
    return dict(STATE)


@router.get("/v1/usage")
async def usage(hours: int = 24, _: Principal = Depends(rt.require(roles=["admin", "reviewer", "approver", "sdf_author"]))):
    rows = await rt.db.fetch_all(
        """SELECT provider, model, coalesce(purpose,'-') AS purpose, count(*) AS calls,
                  sum(CASE WHEN status='ok' THEN 1 ELSE 0 END) AS ok, avg(latency_ms) AS avg_latency_ms,
                  percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95_latency_ms,
                  coalesce(sum(prompt_tokens),0) AS prompt_tokens, coalesce(sum(completion_tokens),0) AS completion_tokens
           FROM calls WHERE ts > now() - make_interval(hours => :h) GROUP BY 1,2,3 ORDER BY calls DESC""", {"h": hours})
    return {"hours": hours, "rows": rows}


async def _startup() -> None:
    await audit.init()
    row = await rt.db.fetch_one("SELECT value FROM settings WHERE key='routing'")
    if row:
        saved = row["value"]
        if saved.get("active") in PROVIDERS and (PROVIDERS[saved["active"]].on_prem or S.allow_cloud):
            STATE.update(saved)


app = create_app(rt, "UAQ IDP · LLM Gateway", routers=[router], on_startup=[_startup], description=__doc__ or "")
