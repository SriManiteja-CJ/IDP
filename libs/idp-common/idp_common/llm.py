"""Client for the llm-gateway (OpenAI-compatible). Every call is an ``llm`` span with the prompt,
response, model, provider, token usage and latency - the basis of AI traceability (FR-031)."""
from __future__ import annotations

import base64
import json
import logging
import re
from typing import Any

from .http import ServiceClient, ServiceError

log = logging.getLogger("idp.llm")


class LLMUnavailable(RuntimeError):
    pass


def image_part(data: bytes, mime: str = "image/png") -> dict:
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}


def extract_json(text: str) -> Any:
    """Parse the first JSON object/array in a model response (handles ```json fences and prose)."""
    if text is None:
        raise ValueError("empty response")
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.S)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass
    for open_, close in (("{", "}"), ("[", "]")):
        s = t.find(open_)
        e = t.rfind(close)
        if s != -1 and e > s:
            try:
                return json.loads(t[s : e + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError(f"no JSON in response: {t[:200]}")


class LLMClient:
    def __init__(self, client: ServiceClient, tracer, default_model: str | None = None) -> None:
        self.client = client
        self.tracer = tracer
        self.default_model = default_model

    async def chat(self, messages: list[dict], *, purpose: str, temperature: float = 0.0, max_tokens: int = 1500,
                   json_mode: bool = False, model: str | None = None, metadata: dict | None = None) -> dict:
        body: dict = {"messages": messages, "temperature": temperature, "max_tokens": max_tokens,
                      "metadata": {"purpose": purpose, **(metadata or {})}}
        if model or self.default_model:
            body["model"] = model or self.default_model
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        prompt_preview = [
            {"role": m["role"], "content": m["content"] if isinstance(m["content"], str)
             else [p if p.get("type") == "text" else {"type": "image", "omitted": True} for p in m["content"]]}
            for m in messages
        ]
        async with self.tracer.span(f"llm.{purpose}", kind="llm", input={"messages": prompt_preview},
                                    attributes={"purpose": purpose}) as sp:
            try:
                r = await self.client.post("/v1/chat/completions", json=body, trace=False)
            except ServiceError as e:
                sp.fail(str(e))
                raise LLMUnavailable(str(e)) from e
            content = r["choices"][0]["message"].get("content") or ""
            usage = r.get("usage") or {}
            sp.set(model=r.get("model"), provider=r.get("provider"), prompt_tokens=usage.get("prompt_tokens"),
                   completion_tokens=usage.get("completion_tokens"), latency_ms=r.get("latency_ms"))
            sp.set_output({"content": content})
            return {"content": content, "model": r.get("model"), "provider": r.get("provider"), "usage": usage}

    async def json(self, messages: list[dict], *, purpose: str, **kw) -> tuple[Any, dict]:
        r = await self.chat(messages, purpose=purpose, json_mode=True, **kw)
        try:
            return extract_json(r["content"]), r
        except ValueError:
            # one repair attempt
            r2 = await self.chat(messages + [{"role": "assistant", "content": r["content"]},
                                             {"role": "user", "content": "Return ONLY valid JSON, no prose."}],
                                 purpose=purpose + ".repair", json_mode=True, **kw)
            return extract_json(r2["content"]), r2

    async def embed(self, texts: list[str], purpose: str = "embedding") -> list[list[float]]:
        async with self.tracer.span(f"llm.{purpose}", kind="llm", attributes={"purpose": purpose, "n": len(texts)}):
            try:
                r = await self.client.post("/v1/embeddings", json={"input": texts}, trace=False)
            except ServiceError as e:
                raise LLMUnavailable(str(e)) from e
            return [d["embedding"] for d in r["data"]]
