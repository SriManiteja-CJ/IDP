"""Async Postgres access (SQLAlchemy Core + asyncpg) and a tiny SQL migration runner.

Each micro-service owns one schema (database-per-service pattern on a shared cluster).
Migrations are plain ``NNN_name.sql`` files applied in order and recorded in
``<schema>.schema_migrations``.
"""
from __future__ import annotations

import datetime as dt
import decimal
import json
import logging
import uuid
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

log = logging.getLogger("idp.db")


def _default(o: Any):
    if isinstance(o, (dt.datetime, dt.date)):
        return o.isoformat()
    if isinstance(o, uuid.UUID):
        return str(o)
    if isinstance(o, decimal.Decimal):
        return float(o)
    if isinstance(o, set):
        return sorted(o)
    if hasattr(o, "model_dump"):
        return o.model_dump(mode="json")
    raise TypeError(f"not JSON serialisable: {type(o)}")


def dumps(v: Any) -> str:
    return json.dumps(v, default=_default, ensure_ascii=False)


class Json:
    """Wrap a value (e.g. a list) that must be bound as JSON rather than a Postgres array."""

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value


class Database:
    def __init__(self, url: str, schema: str, pool_size: int = 10) -> None:
        self.url = url
        self.schema = schema
        self.engine: AsyncEngine = create_async_engine(
            url,
            pool_size=pool_size,
            max_overflow=pool_size,
            pool_pre_ping=True,
            connect_args={"server_settings": {"search_path": f"{schema},public", "application_name": schema}},
        )
        self.vector_enabled = False

    async def close(self) -> None:
        await self.engine.dispose()

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _prep(params: dict | None) -> dict:
        if not params:
            return {}
        out = {}
        for k, v in params.items():
            if isinstance(v, Json):
                out[k] = dumps(v.value)
            elif isinstance(v, dict):
                out[k] = dumps(v)
            else:
                out[k] = v  # lists bind as Postgres arrays
        return out

    async def fetch_all(self, sql: str, params: dict | None = None, conn: AsyncConnection | None = None) -> list[dict]:
        if conn is not None:
            res = await conn.execute(text(sql), self._prep(params))
            return [dict(r._mapping) for r in res]
        # begin() commits on exit so INSERT/UPDATE ... RETURNING statements persist
        async with self.engine.begin() as c:
            res = await c.execute(text(sql), self._prep(params))
            return [dict(r._mapping) for r in res]

    async def fetch_one(self, sql: str, params: dict | None = None, conn: AsyncConnection | None = None) -> dict | None:
        rows = await self.fetch_all(sql, params, conn)
        return rows[0] if rows else None

    async def fetch_val(self, sql: str, params: dict | None = None, conn: AsyncConnection | None = None) -> Any:
        row = await self.fetch_one(sql, params, conn)
        return next(iter(row.values())) if row else None

    async def execute(self, sql: str, params: dict | None = None, conn: AsyncConnection | None = None) -> int:
        if conn is not None:
            res = await conn.execute(text(sql), self._prep(params))
            return res.rowcount or 0
        async with self.engine.begin() as c:
            res = await c.execute(text(sql), self._prep(params))
            return res.rowcount or 0

    async def execute_many(self, sql: str, rows: Iterable[dict], conn: AsyncConnection | None = None) -> None:
        batch = [self._prep(r) for r in rows]
        if not batch:
            return
        if conn is not None:
            await conn.execute(text(sql), batch)
            return
        async with self.engine.begin() as c:
            await c.execute(text(sql), batch)

    def begin(self):
        return self.engine.begin()

    # ------------------------------------------------------------------ migrations
    async def ensure_schema(self) -> None:
        async with self.engine.begin() as c:
            await c.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{self.schema}"'))
            await c.execute(text("CREATE EXTENSION IF NOT EXISTS pgcrypto"))
            avail = await c.execute(text("SELECT 1 FROM pg_available_extensions WHERE name='vector'"))
            if avail.first():
                try:
                    await c.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
                    self.vector_enabled = True
                except Exception as e:  # pragma: no cover - permissions
                    log.warning("pgvector not enabled: %s", e)
            await c.execute(
                text(
                    f'CREATE TABLE IF NOT EXISTS "{self.schema}".schema_migrations ('
                    "version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
                )
            )
        # pgvector may already be installed by another service
        async with self.engine.connect() as c:
            r = await c.execute(text("SELECT 1 FROM pg_extension WHERE extname='vector'"))
            self.vector_enabled = bool(r.first())

    async def migrate(self, migrations_dir: str | Path) -> list[str]:
        await self.ensure_schema()
        d = Path(migrations_dir)
        if not d.exists():
            return []
        applied = {r["version"] for r in await self.fetch_all(f'SELECT version FROM "{self.schema}".schema_migrations')}
        done = []
        for f in sorted(d.glob("*.sql")):
            if f.stem in applied:
                continue
            sql = f.read_text(encoding="utf-8")
            if "-- requires: vector" in sql and not self.vector_enabled:
                import re as _re

                sql = _re.sub(r"\bvector\(\d+\)", "float8[]", sql)
                sql = "\n".join(l for l in sql.splitlines() if "USING hnsw" not in l and "USING ivfflat" not in l)
            async with self.engine.begin() as c:
                raw = await c.get_raw_connection()
                await raw.driver_connection.execute(f'SET search_path TO "{self.schema}", public;\n' + sql)
                await c.execute(
                    text(f'INSERT INTO "{self.schema}".schema_migrations(version) VALUES (:v)'), {"v": f.stem}
                )
            log.info("applied migration %s.%s", self.schema, f.stem)
            done.append(f.stem)
        return done


def row_json(v: Any) -> Any:
    """JSONB columns arrive as str with asyncpg via SQLAlchemy text(); normalise to python objects."""
    if isinstance(v, str) and v[:1] in ("{", "["):
        try:
            return json.loads(v)
        except json.JSONDecodeError:
            return v
    return v


def jsonify_row(row: dict | None, *cols: str) -> dict | None:
    if row is None:
        return None
    for c in cols:
        if c in row:
            row[c] = row_json(row[c])
    return row
