"""FastAPI application factory and per-service runtime (db, tracer, auth, peer clients)."""
from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Awaitable, Callable, Iterable

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

from .config import BaseServiceSettings
from .db import Database
from .http import ServiceClient, ServiceError
from .logging import request_id_var, setup_logging
from .security import ServiceTokenProvider, TokenVerifier, make_auth_dependency
from .tracing import Tracer

log = logging.getLogger("idp.service")

REQS = Counter("idp_http_requests_total", "HTTP requests", ["service", "method", "route", "status"])
LAT = Histogram("idp_http_request_seconds", "HTTP latency", ["service", "method", "route"],
                buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30))


class ServiceRuntime:
    def __init__(self, settings: BaseServiceSettings, migrations_dir: str | Path | None = None, token_scope: str = "") -> None:
        self.settings = settings
        setup_logging(settings.service_name, settings.log_level, settings.log_json)
        self.db = Database(settings.database_url, settings.db_schema, settings.db_pool_size)
        self.tracer = Tracer(settings.service_name, self.db, settings.trace_store_payloads, settings.trace_payload_max_chars)
        self.verifier = TokenVerifier(settings)
        self.migrations_dir = migrations_dir
        self.tokens: ServiceTokenProvider | None = None
        if settings.service_client_id and not settings.auth_disabled:
            self.tokens = ServiceTokenProvider(settings.auth_token_url, settings.service_client_id, settings.service_client_secret, token_scope)
        self._clients: dict[str, ServiceClient] = {}
        self.require = make_auth_dependency(lambda: self.verifier, lambda: self.settings)
        self.ready = False

    def client(self, name: str, base_url: str, timeout: float = 60.0) -> ServiceClient:
        if name not in self._clients:
            self._clients[name] = ServiceClient(base_url, self.tracer, self.tokens, timeout=timeout, name=name)
        return self._clients[name]

    async def startup(self) -> None:
        if self.settings.db_auto_migrate and self.migrations_dir:
            await self.db.migrate(self.migrations_dir)
        else:
            await self.db.ensure_schema()
        await self.tracer.start()
        self.ready = True

    async def shutdown(self) -> None:
        await self.tracer.stop()
        for c in self._clients.values():
            await c.close()
        await self.db.close()


Hook = Callable[[], Awaitable[None]]


def create_app(
    rt: ServiceRuntime,
    title: str,
    routers: Iterable = (),
    on_startup: Iterable[Hook] = (),
    on_shutdown: Iterable[Hook] = (),
    version: str = "1.0.0",
    description: str = "",
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await rt.startup()
        for h in on_startup:
            await h()
        log.info("%s started", rt.settings.service_name)
        yield
        for h in on_shutdown:
            await h()
        await rt.shutdown()

    app = FastAPI(title=title, version=version, description=description, lifespan=lifespan,
                  docs_url="/docs", openapi_url="/openapi.json")
    app.state.rt = rt
    origins = [o.strip() for o in rt.settings.cors_origins.split(",") if o.strip()]
    app.add_middleware(CORSMiddleware, allow_origins=origins or ["*"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

    @app.middleware("http")
    async def context_mw(request: Request, call_next):
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        request_id_var.set(rid)
        rt.tracer.adopt(request.headers.get("traceparent"), request.headers.get("x-idp-application-id"))
        t0 = time.perf_counter()
        route = request.url.path
        traced = request.method not in ("GET", "HEAD", "OPTIONS") or bool(request.headers.get("traceparent"))
        if route in ("/health", "/ready", "/metrics"):
            traced = False
        try:
            if traced:
                async with rt.tracer.span(f"{request.method} {route}", kind="server",
                                          attributes={"service": rt.settings.service_name, "request_id": rid}) as sp:
                    response = await call_next(request)
                    sp.set(status_code=response.status_code)
                    if response.status_code >= 500:
                        sp.fail(f"HTTP {response.status_code}")
            else:
                response = await call_next(request)
        finally:
            el = time.perf_counter() - t0
            r = request.scope.get("route")
            tmpl = getattr(r, "path", route)
            LAT.labels(rt.settings.service_name, request.method, tmpl).observe(el)
        REQS.labels(rt.settings.service_name, request.method, tmpl, response.status_code).inc()
        response.headers["x-request-id"] = rid
        response.headers["x-processing-ms"] = f"{el * 1000:.1f}"
        return response

    @app.exception_handler(ServiceError)
    async def service_error_handler(_: Request, exc: ServiceError):
        return JSONResponse(status_code=502, content={"detail": "upstream service error", "upstream": exc.url, "status": exc.status})

    @app.get("/health", tags=["ops"])
    async def health():
        return {"status": "ok", "service": rt.settings.service_name}

    @app.get("/ready", tags=["ops"])
    async def ready():
        try:
            await rt.db.fetch_val("SELECT 1")
            return {"status": "ready" if rt.ready else "starting"}
        except Exception as e:  # noqa: BLE001
            return JSONResponse(status_code=503, content={"status": "db-unavailable", "error": str(e)})

    @app.get("/metrics", tags=["ops"])
    async def metrics():
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    for r in routers:
        app.include_router(r)
    return app
