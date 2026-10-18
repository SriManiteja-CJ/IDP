"""Distributed tracing for agents, tools, LLM calls and HTTP hops.

Spans are written (buffered, asynchronously) to ``telemetry.spans`` in Postgres, which
gives the dashboard complete per-application traceability and the agent visual flow.
Context is propagated between services with the W3C ``traceparent`` header and an
``x-idp-application-id`` baggage header.
"""
from __future__ import annotations

import asyncio
import contextvars
import datetime as dt
import logging
import re
import secrets
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from .db import Database, dumps
from .logging import trace_id_var

log = logging.getLogger("idp.tracing")

_current_span: contextvars.ContextVar["Span | None"] = contextvars.ContextVar("current_span", default=None)
_baggage: contextvars.ContextVar[dict] = contextvars.ContextVar("baggage", default={})

TELEMETRY_DDL = """
CREATE SCHEMA IF NOT EXISTS telemetry;
CREATE TABLE IF NOT EXISTS telemetry.spans (
  span_id        text PRIMARY KEY,
  trace_id       text NOT NULL,
  parent_id      text,
  service        text NOT NULL,
  name           text NOT NULL,
  kind           text NOT NULL DEFAULT 'internal',
  status         text NOT NULL DEFAULT 'ok',
  application_id text,
  document_id    text,
  started_at     timestamptz NOT NULL,
  ended_at       timestamptz,
  duration_ms    double precision,
  attributes     jsonb NOT NULL DEFAULT '{}'::jsonb,
  input          jsonb,
  output         jsonb,
  events         jsonb NOT NULL DEFAULT '[]'::jsonb,
  error          text
);
CREATE INDEX IF NOT EXISTS spans_trace_idx ON telemetry.spans(trace_id);
CREATE INDEX IF NOT EXISTS spans_app_idx ON telemetry.spans(application_id);
CREATE INDEX IF NOT EXISTS spans_name_idx ON telemetry.spans(name, started_at DESC);
CREATE INDEX IF NOT EXISTS spans_started_idx ON telemetry.spans(started_at DESC);
"""

EID_RX = re.compile(r"\b784-?\d{4}-?\d{7}-?\d\b")


def redact(value: Any, max_chars: int = 8000) -> Any:
    """Mask Emirates ID numbers (PDPL) and cap payload size."""
    s = dumps(value) if not isinstance(value, str) else value
    s = EID_RX.sub(lambda m: m.group(0)[:3] + "-****-*******-" + m.group(0)[-1], s)
    if len(s) > max_chars:
        return {"_truncated": True, "preview": s[:max_chars]}
    if isinstance(value, str):
        return s
    try:
        import json

        return json.loads(s)
    except Exception:  # noqa: BLE001
        return s


def new_trace_id() -> str:
    return secrets.token_hex(16)


def new_span_id() -> str:
    return secrets.token_hex(8)


@dataclass
class Span:
    tracer: "Tracer"
    name: str
    kind: str
    trace_id: str
    span_id: str
    parent_id: str | None
    attributes: dict = field(default_factory=dict)
    input: Any = None
    output: Any = None
    events: list = field(default_factory=list)
    status: str = "ok"
    error: str | None = None
    application_id: str | None = None
    document_id: str | None = None
    started: float = field(default_factory=time.time)
    _t0: float = field(default_factory=time.perf_counter)

    def set(self, **attrs) -> None:
        self.attributes.update(attrs)

    def set_output(self, output: Any) -> None:
        self.output = output

    def add_event(self, name: str, data: dict | None = None) -> None:
        self.events.append({"name": name, "ts": dt.datetime.now(dt.timezone.utc).isoformat(), **(data or {})})

    def fail(self, error: str) -> None:
        self.status = "error"
        self.error = error[:4000]

    @property
    def traceparent(self) -> str:
        return f"00-{self.trace_id}-{self.span_id}-01"


class Tracer:
    def __init__(self, service: str, db: Database | None, store_payloads: bool = True, max_chars: int = 8000) -> None:
        self.service = service
        self.db = db
        self.store_payloads = store_payloads
        self.max_chars = max_chars
        self._queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=50000)
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        if self.db is None:
            return
        async with self.db.begin() as c:
            raw = await c.get_raw_connection()
            await raw.driver_connection.execute(TELEMETRY_DDL)
        self._task = asyncio.create_task(self._writer())

    async def stop(self) -> None:
        if self._task:
            await self.flush()
            self._task.cancel()

    async def flush(self) -> None:
        if self.db is None:
            return
        batch = []
        while not self._queue.empty():
            batch.append(self._queue.get_nowait())
        if batch:
            await self._write(batch)

    async def _writer(self) -> None:
        while True:
            try:
                first = await self._queue.get()
                batch = [first]
                await asyncio.sleep(0.25)
                while not self._queue.empty() and len(batch) < 500:
                    batch.append(self._queue.get_nowait())
                await self._write(batch)
            except asyncio.CancelledError:
                return
            except Exception as e:  # noqa: BLE001
                log.warning("span write failed: %s", e)

    async def _write(self, batch: list[dict]) -> None:
        assert self.db is not None
        await self.db.execute_many(
            """INSERT INTO telemetry.spans(span_id, trace_id, parent_id, service, name, kind, status, application_id,
                 document_id, started_at, ended_at, duration_ms, attributes, input, output, events, error)
               VALUES (:span_id, :trace_id, :parent_id, :service, :name, :kind, :status, :application_id, :document_id,
                 :started_at, :ended_at, :duration_ms, CAST(:attributes AS jsonb), CAST(:input AS jsonb),
                 CAST(:output AS jsonb), CAST(:events AS jsonb), :error)
               ON CONFLICT (span_id) DO UPDATE SET status=EXCLUDED.status, ended_at=EXCLUDED.ended_at,
                 duration_ms=EXCLUDED.duration_ms, output=EXCLUDED.output, events=EXCLUDED.events, error=EXCLUDED.error,
                 attributes=EXCLUDED.attributes""",
            batch,
        )

    # ------------------------------------------------------------------ context
    @staticmethod
    def current() -> Span | None:
        return _current_span.get()

    @staticmethod
    def baggage() -> dict:
        return dict(_baggage.get())

    @staticmethod
    def set_baggage(**kv) -> None:
        b = dict(_baggage.get())
        b.update({k: v for k, v in kv.items() if v is not None})
        _baggage.set(b)

    @staticmethod
    def adopt(traceparent: str | None, application_id: str | None = None) -> None:
        """Continue a remote trace (called by HTTP middleware)."""
        if traceparent:
            parts = traceparent.split("-")
            if len(parts) >= 4 and len(parts[1]) == 32:
                Tracer.set_baggage(trace_id=parts[1], remote_parent=parts[2])
                trace_id_var.set(parts[1])
        if application_id:
            Tracer.set_baggage(application_id=application_id)

    def outbound_headers(self) -> dict:
        sp = _current_span.get()
        b = _baggage.get()
        h = {}
        if sp:
            h["traceparent"] = sp.traceparent
        elif b.get("trace_id"):
            h["traceparent"] = f"00-{b['trace_id']}-{b.get('remote_parent', new_span_id())}-01"
        app = (sp.application_id if sp else None) or b.get("application_id")
        if app:
            h["x-idp-application-id"] = str(app)
        return h

    @asynccontextmanager
    async def span(
        self,
        name: str,
        kind: str = "internal",
        attributes: dict | None = None,
        input: Any = None,
        application_id: str | None = None,
        document_id: str | None = None,
        new_trace: bool = False,
        trace_id: str | None = None,
    ):
        parent = _current_span.get()
        b = _baggage.get()
        if new_trace:
            tid, pid = trace_id or new_trace_id(), None
        elif parent:
            tid, pid = parent.trace_id, parent.span_id
        else:
            tid, pid = b.get("trace_id") or new_trace_id(), b.get("remote_parent")
        sp = Span(
            tracer=self,
            name=name,
            kind=kind,
            trace_id=tid,
            span_id=new_span_id(),
            parent_id=pid,
            attributes=dict(attributes or {}),
            input=input,
            application_id=application_id or (parent.application_id if parent else None) or b.get("application_id"),
            document_id=document_id or (parent.document_id if parent else None) or b.get("document_id"),
        )
        token = _current_span.set(sp)
        tok2 = trace_id_var.set(tid)
        try:
            yield sp
        except Exception as e:
            sp.fail(f"{type(e).__name__}: {e}")
            raise
        finally:
            _current_span.reset(token)
            trace_id_var.reset(tok2)
            self._emit(sp)

    def _emit(self, sp: Span) -> None:
        dur = (time.perf_counter() - sp._t0) * 1000
        started = dt.datetime.fromtimestamp(sp.started, dt.timezone.utc)
        rec = {
            "span_id": sp.span_id,
            "trace_id": sp.trace_id,
            "parent_id": sp.parent_id,
            "service": self.service,
            "name": sp.name,
            "kind": sp.kind,
            "status": sp.status,
            "application_id": str(sp.application_id) if sp.application_id else None,
            "document_id": str(sp.document_id) if sp.document_id else None,
            "started_at": started,
            "ended_at": started + dt.timedelta(milliseconds=dur),
            "duration_ms": round(dur, 2),
            "attributes": dumps(sp.attributes),
            "input": dumps(redact(sp.input, self.max_chars)) if (self.store_payloads and sp.input is not None) else None,
            "output": dumps(redact(sp.output, self.max_chars)) if (self.store_payloads and sp.output is not None) else None,
            "events": dumps(sp.events),
            "error": sp.error,
        }
        if self.db is None:
            return
        try:
            self._queue.put_nowait(rec)
        except asyncio.QueueFull:  # pragma: no cover
            log.warning("span queue full; dropping span %s", sp.name)
