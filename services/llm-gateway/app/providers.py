"""LLM providers behind one OpenAI-compatible facade.

* local     - Qwen2.5-VL served by vLLM on 2x NVIDIA L40S (tensor parallel), data stays on-prem (FR-030)
* cloud     - any OpenAI-compatible endpoint (e.g. Alibaba DashScope Qwen-VL), for testing only
* anthropic - Claude via the official Anthropic SDK (optional, testing only)
* mock      - deterministic, offline; signals "inconclusive" so agents use their heuristic engines
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import math
import re
import time

import httpx

log = logging.getLogger("llm_gateway.providers")


class ProviderError(RuntimeError):
    pass


class Provider:
    name = "base"
    kind = "base"
    on_prem = True

    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg

    @property
    def model(self) -> str:
        return self.cfg.get("model", "")

    async def chat(self, body: dict) -> dict:
        raise NotImplementedError

    async def embed(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError

    async def health(self) -> dict:
        return {"ok": True}


class OpenAICompatProvider(Provider):
    kind = "openai_compatible"

    def __init__(self, cfg: dict, name: str, on_prem: bool) -> None:
        super().__init__(cfg)
        self.name = name
        self.on_prem = on_prem
        self._client = httpx.AsyncClient(base_url=cfg["base_url"].rstrip("/"), timeout=cfg.get("timeout_s", 120))
        self._sem = asyncio.Semaphore(int(cfg.get("max_concurrency", 1)))
        self._max_retries = int(cfg.get("max_retries", 4))

    def _headers(self) -> dict:
        h = {"content-type": "application/json"}
        if self.cfg.get("api_key"):
            h["authorization"] = f"Bearer {self.cfg['api_key']}"
        return h

    @staticmethod
    def _retry_delay(r: httpx.Response, attempt: int) -> float:
        ra = r.headers.get("retry-after")
        if ra:
            try:
                return min(90.0, max(1.0, float(ra)) + 0.5)
            except ValueError:
                pass
        m = re.search(r"try again in (\d+(?:\.\d+)?)\s*(ms|s)", r.text, re.I)
        if m:
            val = float(m.group(1)) / (1000.0 if m.group(2).lower() == "ms" else 1.0)
            return min(90.0, max(1.0, val) + 0.5)
        return min(60.0, 5.0 * (2 ** attempt))

    async def chat(self, body: dict) -> dict:
        payload = {k: v for k, v in body.items() if k not in ("metadata", "provider")}
        payload["model"] = self.model if not body.get("model") or self.cfg.get("force_model", True) else body["model"]
        if payload.get("response_format", {}).get("type") == "json_object" and not self.cfg.get("supports_json_mode", True):
            payload.pop("response_format")
        async with self._sem:
            for attempt in range(self._max_retries + 1):
                r = await self._client.post("/chat/completions", json=payload, headers=self._headers())
                if r.status_code == 429 and attempt < self._max_retries:
                    wait_s = self._retry_delay(r, attempt)
                    log.warning("%s HTTP 429 (attempt %d/%d); sleeping %.1fs", self.name, attempt + 1, self._max_retries + 1, wait_s)
                    await asyncio.sleep(wait_s)
                    continue
                if r.status_code >= 400:
                    raise ProviderError(f"{self.name} HTTP {r.status_code}: {r.text[:300]}")
                return r.json()
        raise ProviderError(f"{self.name} HTTP 429: retries exhausted")

    async def embed(self, texts: list[str]) -> list[list[float]]:
        model = self.cfg.get("embed_model") or self.model
        r = await self._client.post("/embeddings", json={"model": model, "input": texts}, headers=self._headers())
        if r.status_code >= 400:
            raise ProviderError(f"{self.name} embeddings HTTP {r.status_code}: {r.text[:300]}")
        return [d["embedding"] for d in r.json()["data"]]

    async def health(self) -> dict:
        try:
            r = await self._client.get("/models", headers=self._headers(), timeout=5)
            ok = r.status_code < 400
            models = [m.get("id") for m in r.json().get("data", [])] if ok else []
            return {"ok": ok, "status": r.status_code, "models": models}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}


class AnthropicProvider(Provider):
    """Claude via the official SDK. OpenAI-style messages are translated to Messages API blocks."""

    kind = "anthropic"
    name = "anthropic"
    on_prem = False

    def __init__(self, cfg: dict) -> None:
        super().__init__(cfg)
        import anthropic  # optional dependency

        self._anthropic = anthropic
        self._client = anthropic.AsyncAnthropic(api_key=cfg.get("api_key") or None, timeout=cfg.get("timeout_s", 120))

    @staticmethod
    def _convert_content(content) -> list[dict] | str:
        if isinstance(content, str):
            return content
        blocks = []
        for part in content:
            if part.get("type") == "text":
                blocks.append({"type": "text", "text": part["text"]})
            elif part.get("type") == "image_url":
                url = part["image_url"]["url"]
                m = re.match(r"data:([^;]+);base64,(.*)", url, re.S)
                if m:
                    blocks.append({"type": "image", "source": {"type": "base64", "media_type": m.group(1), "data": m.group(2)}})
                else:
                    blocks.append({"type": "image", "source": {"type": "url", "url": url}})
        # images before text works best
        return sorted(blocks, key=lambda b: 0 if b["type"] == "image" else 1)

    async def chat(self, body: dict) -> dict:
        system = "\n\n".join(m["content"] for m in body["messages"] if m["role"] == "system" and isinstance(m["content"], str))
        msgs = [{"role": m["role"], "content": self._convert_content(m["content"])} for m in body["messages"] if m["role"] != "system"]
        if body.get("response_format", {}).get("type") == "json_object":
            system = (system + "\n\nRespond with a single valid JSON object only.").strip()
        kwargs = dict(model=self.model, max_tokens=max(int(body.get("max_tokens") or 4096), 4096), messages=msgs)
        if system:
            kwargs["system"] = system
        # sampling parameters are not accepted by current Claude models; effort controls depth
        kwargs["output_config"] = {"effort": self.cfg.get("effort", "medium")}
        if self.cfg.get("refusal_fallback", True):
            kwargs["betas"] = ["server-side-fallback-2026-07-01"]
            kwargs["fallbacks"] = "default"
        try:
            resp = await self._client.beta.messages.create(**kwargs)
        except self._anthropic.APIStatusError as e:
            raise ProviderError(f"anthropic HTTP {e.status_code}: {e.message}") from e
        except self._anthropic.APIConnectionError as e:
            raise ProviderError(f"anthropic connection error: {e}") from e
        if resp.stop_reason == "refusal":
            raise ProviderError("anthropic refusal: " + str(getattr(resp, "stop_details", None)))
        text = "".join(b.text for b in resp.content if b.type == "text")
        return {
            "id": resp.id, "object": "chat.completion", "model": resp.model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": resp.stop_reason}],
            "usage": {"prompt_tokens": resp.usage.input_tokens, "completion_tokens": resp.usage.output_tokens},
        }

    async def embed(self, texts: list[str]) -> list[list[float]]:
        raise ProviderError("anthropic provider has no embeddings endpoint; configure EMBED_PROVIDER")

    async def health(self) -> dict:
        return {"ok": bool(self.cfg.get("api_key")), "note": "API key configured" if self.cfg.get("api_key") else "no API key"}


class MockProvider(Provider):
    kind = "mock"
    name = "mock"

    def __init__(self, cfg: dict) -> None:
        super().__init__(cfg)
        self.dim = int(cfg.get("embed_dim", 1024))

    async def chat(self, body: dict) -> dict:
        last = body["messages"][-1]["content"]
        text = last if isinstance(last, str) else " ".join(p.get("text", "") for p in last if p.get("type") == "text")
        purpose = (body.get("metadata") or {}).get("purpose", "")
        if purpose == "health":
            content = json.dumps({"ok": True})
        else:
            content = json.dumps({"_mock": True, "result": None, "confidence": 0.0,
                                  "reason": "mock LLM provider: no model judgement available", "echo_chars": len(text)})
        return {"id": "mock-" + hashlib.md5(text.encode()).hexdigest()[:10], "object": "chat.completion", "model": "mock-1",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": len(text) // 4, "completion_tokens": len(content) // 4}}

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [hash_embedding(t, self.dim) for t in texts]


def hash_embedding(text: str, dim: int = 1024) -> list[float]:
    """Deterministic bag-of-ngrams embedding (feature hashing) - adequate for offline tests."""
    v = [0.0] * dim
    t = re.sub(r"\s+", " ", text.lower())
    toks = re.findall(r"[\w؀-ۿ]+", t)
    feats = toks + [a + "_" + b for a, b in zip(toks, toks[1:])]
    for f in feats:
        h = int(hashlib.blake2b(f.encode(), digest_size=8).hexdigest(), 16)
        v[h % dim] += 1.0 if (h >> 20) & 1 else -1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def has_images(body: dict) -> bool:
    for m in body.get("messages", []):
        if isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"]):
            return True
    return False


def image_bytes(body: dict) -> int:
    n = 0
    for m in body.get("messages", []):
        if isinstance(m.get("content"), list):
            for p in m["content"]:
                if p.get("type") == "image_url":
                    url = p["image_url"]["url"]
                    n += len(base64.b64decode(url.split(",", 1)[1])) if url.startswith("data:") else 0
    return n


def now_ms() -> float:
    return time.perf_counter() * 1000
