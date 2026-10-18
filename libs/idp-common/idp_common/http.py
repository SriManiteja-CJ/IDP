"""Authenticated, trace-propagating HTTP client for service-to-service calls."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from .security import ServiceTokenProvider
from .tracing import Tracer

log = logging.getLogger("idp.http")


class ServiceError(RuntimeError):
    def __init__(self, status: int, body: str, url: str) -> None:
        super().__init__(f"{url} -> {status}: {body[:300]}")
        self.status = status
        self.body = body
        self.url = url


class ServiceClient:
    def __init__(
        self,
        base_url: str,
        tracer: Tracer,
        tokens: ServiceTokenProvider | None,
        timeout: float = 60.0,
        retries: int = 2,
        name: str = "",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.tracer = tracer
        self.tokens = tokens
        self.retries = retries
        self.name = name or base_url
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=timeout)

    async def close(self) -> None:
        await self._client.aclose()

    async def request(self, method: str, path: str, *, trace: bool = True, **kw) -> Any:
        headers = dict(kw.pop("headers", {}) or {})
        if self.tokens is not None:
            headers["authorization"] = f"Bearer {await self.tokens.token()}"
        attempt = 0
        while True:
            attempt += 1
            try:
                if trace:
                    async with self.tracer.span(f"http {method} {self.name}{path.split('?')[0]}", kind="http",
                                                attributes={"peer": self.name, "attempt": attempt}) as sp:
                        headers.update(self.tracer.outbound_headers())
                        r = await self._client.request(method, path, headers=headers, **kw)
                        sp.set(status_code=r.status_code)
                        if r.status_code >= 400:
                            sp.fail(f"HTTP {r.status_code}")
                else:
                    headers.update(self.tracer.outbound_headers())
                    r = await self._client.request(method, path, headers=headers, **kw)
            except (httpx.ConnectError, httpx.ReadTimeout, httpx.RemoteProtocolError) as e:
                if attempt > self.retries:
                    raise ServiceError(503, str(e), self.base_url + path) from e
                await asyncio.sleep(0.4 * attempt)
                continue
            if r.status_code in (502, 503, 504) and attempt <= self.retries:
                await asyncio.sleep(0.4 * attempt)
                continue
            if r.status_code >= 400:
                raise ServiceError(r.status_code, r.text, self.base_url + path)
            if r.headers.get("content-type", "").startswith("application/json"):
                return r.json()
            return r.content

    async def get(self, path: str, **kw) -> Any:
        return await self.request("GET", path, **kw)

    async def post(self, path: str, **kw) -> Any:
        return await self.request("POST", path, **kw)

    async def put(self, path: str, **kw) -> Any:
        return await self.request("PUT", path, **kw)
