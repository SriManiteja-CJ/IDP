"""Tamper-evident audit trail (NFR-007, FR-031).

Events are appended to ``telemetry.audit_events``; each row stores the SHA-256 of
(previous hash + canonical event JSON), so any edit or deletion breaks the chain. A
transaction-level advisory lock serialises appends across all service replicas.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import text

from .db import Database, dumps

AUDIT_DDL = """
CREATE SCHEMA IF NOT EXISTS telemetry;
CREATE TABLE IF NOT EXISTS telemetry.audit_events (
  id          bigserial PRIMARY KEY,
  ts          timestamptz NOT NULL DEFAULT now(),
  service     text NOT NULL,
  actor       text NOT NULL,
  actor_type  text NOT NULL DEFAULT 'user',
  action      text NOT NULL,
  entity_type text,
  entity_id   text,
  details     jsonb NOT NULL DEFAULT '{}'::jsonb,
  ip          text,
  trace_id    text,
  prev_hash   text NOT NULL,
  hash        text NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_entity_idx ON telemetry.audit_events(entity_type, entity_id);
CREATE INDEX IF NOT EXISTS audit_ts_idx ON telemetry.audit_events(ts DESC);
"""

GENESIS = "0" * 64
LOCK_KEY = 74_110_001


def chain_hash(prev: str, payload: dict) -> str:
    canon = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))
    return hashlib.sha256((prev + canon).encode()).hexdigest()


class AuditLog:
    def __init__(self, db: Database, service: str) -> None:
        self.db = db
        self.service = service

    async def init(self) -> None:
        async with self.db.begin() as c:
            raw = await c.get_raw_connection()
            await raw.driver_connection.execute(AUDIT_DDL)

    async def record(self, actor: str, action: str, entity_type: str | None = None, entity_id: str | None = None,
                     details: dict | None = None, actor_type: str = "user", ip: str | None = None,
                     trace_id: str | None = None) -> dict:
        # hash exactly what is stored: round-trip through the storage serialiser (datetimes -> ISO strings, ...)
        details = json.loads(dumps(details or {}))
        async with self.db.begin() as c:
            await c.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": LOCK_KEY})
            prev = (await c.execute(text("SELECT hash FROM telemetry.audit_events ORDER BY id DESC LIMIT 1"))).scalar()
            prev = prev or GENESIS
            payload = {"service": self.service, "actor": actor, "actor_type": actor_type, "action": action,
                       "entity_type": entity_type, "entity_id": entity_id, "details": details}
            h = chain_hash(prev, payload)
            row = (await c.execute(
                text("""INSERT INTO telemetry.audit_events(service, actor, actor_type, action, entity_type, entity_id,
                        details, ip, trace_id, prev_hash, hash)
                        VALUES (:service,:actor,:actor_type,:action,:entity_type,:entity_id,CAST(:details AS jsonb),:ip,
                        :trace_id,:prev,:hash) RETURNING id, ts"""),
                {**payload, "details": dumps(details), "ip": ip, "trace_id": trace_id, "prev": prev, "hash": h},
            )).first()
        return {"id": row[0], "ts": row[1].isoformat(), "hash": h}

    async def verify_chain(self, limit: int = 100000) -> dict:
        rows = await self.db.fetch_all(
            "SELECT id, service, actor, actor_type, action, entity_type, entity_id, details, prev_hash, hash "
            "FROM telemetry.audit_events ORDER BY id LIMIT :l", {"l": limit})
        prev = GENESIS
        for r in rows:
            payload = {k: r[k] for k in ("service", "actor", "actor_type", "action", "entity_type", "entity_id")}
            payload["details"] = r["details"] if isinstance(r["details"], dict) else json.loads(r["details"] or "{}")
            if r["prev_hash"] != prev or chain_hash(prev, payload) != r["hash"]:
                return {"valid": False, "broken_at": r["id"], "checked": rows.index(r)}
            prev = r["hash"]
        return {"valid": True, "checked": len(rows), "head": prev}

    @staticmethod
    def ip_of(request: Any) -> str | None:
        try:
            return request.headers.get("x-forwarded-for", request.client.host if request.client else None)
        except Exception:  # noqa: BLE001
            return None
