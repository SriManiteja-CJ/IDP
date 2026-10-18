"""Durable job queue on Postgres (``FOR UPDATE SKIP LOCKED``) with retries and backoff.

Used for asynchronous application processing, webhooks and outbound integration pushes.
Horizontal scaling (NFR-003): run more worker replicas; each claims jobs atomically.
"""
from __future__ import annotations

import asyncio
import logging
import socket
import traceback
from typing import Awaitable, Callable

from .db import Database

log = logging.getLogger("idp.jobs")

JOBS_DDL = """
CREATE TABLE IF NOT EXISTS {schema}.jobs (
  id            bigserial PRIMARY KEY,
  queue         text NOT NULL,
  payload       jsonb NOT NULL,
  status        text NOT NULL DEFAULT 'queued',  -- queued | running | done | failed | dead
  attempts      int NOT NULL DEFAULT 0,
  max_attempts  int NOT NULL DEFAULT 5,
  run_after     timestamptz NOT NULL DEFAULT now(),
  locked_by     text,
  locked_at     timestamptz,
  last_error    text,
  dedupe_key    text,
  created_at    timestamptz NOT NULL DEFAULT now(),
  finished_at   timestamptz
);
CREATE INDEX IF NOT EXISTS jobs_claim_idx ON {schema}.jobs(queue, status, run_after);
CREATE UNIQUE INDEX IF NOT EXISTS jobs_dedupe_idx ON {schema}.jobs(queue, dedupe_key) WHERE dedupe_key IS NOT NULL;
"""

Handler = Callable[[dict], Awaitable[None]]


class JobQueue:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.worker_id = f"{socket.gethostname()}-{id(self) % 10000}"
        self._handlers: dict[str, tuple[Handler, int]] = {}
        self._tasks: list[asyncio.Task] = []
        self._wake = asyncio.Event()

    async def init(self) -> None:
        async with self.db.begin() as c:
            raw = await c.get_raw_connection()
            await raw.driver_connection.execute(JOBS_DDL.format(schema=f'"{self.db.schema}"'))

    async def enqueue(self, queue: str, payload: dict, *, delay_s: float = 0, max_attempts: int = 5,
                      dedupe_key: str | None = None) -> int | None:
        row = await self.db.fetch_one(
            """INSERT INTO jobs(queue, payload, run_after, max_attempts, dedupe_key)
               VALUES (:q, CAST(:p AS jsonb), now() + make_interval(secs => :d), :m, :k)
               ON CONFLICT DO NOTHING RETURNING id""",
            {"q": queue, "p": payload, "d": delay_s, "m": max_attempts, "k": dedupe_key},
        )
        self._wake.set()
        return row["id"] if row else None

    def register(self, queue: str, handler: Handler, concurrency: int = 4) -> None:
        self._handlers[queue] = (handler, concurrency)

    async def start(self) -> None:
        for q, (h, n) in self._handlers.items():
            for i in range(n):
                self._tasks.append(asyncio.create_task(self._loop(q, h, i)))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        self._tasks.clear()

    async def _claim(self, queue: str) -> dict | None:
        return await self.db.fetch_one(
            """UPDATE jobs SET status='running', attempts=attempts+1, locked_by=:w, locked_at=now()
               WHERE id = (SELECT id FROM jobs WHERE queue=:q AND status IN ('queued','failed') AND run_after <= now()
                           ORDER BY run_after, id FOR UPDATE SKIP LOCKED LIMIT 1)
               RETURNING id, payload, attempts, max_attempts""",
            {"q": queue, "w": self.worker_id},
        )

    async def _loop(self, queue: str, handler: Handler, idx: int) -> None:
        # recover jobs stuck in 'running' from a crashed worker (lease 10 min)
        if idx == 0:
            await self.db.execute(
                "UPDATE jobs SET status='failed' WHERE queue=:q AND status='running' AND locked_at < now() - interval '10 minutes'",
                {"q": queue},
            )
        while True:
            try:
                job = await self._claim(queue)
                if not job:
                    self._wake.clear()
                    try:
                        await asyncio.wait_for(self._wake.wait(), timeout=1.0)
                    except asyncio.TimeoutError:
                        pass
                    continue
                try:
                    await handler(job["payload"])
                    await self.db.execute("UPDATE jobs SET status='done', finished_at=now(), last_error=NULL WHERE id=:id", {"id": job["id"]})
                except Exception as e:  # noqa: BLE001
                    dead = job["attempts"] >= job["max_attempts"]
                    backoff = min(300, 2 ** job["attempts"])
                    log.warning("job %s on %s failed (attempt %s): %s", job["id"], queue, job["attempts"], e)
                    await self.db.execute(
                        """UPDATE jobs SET status=:s, last_error=:e, run_after=now() + make_interval(secs => :b),
                           finished_at = CASE WHEN :s='dead' THEN now() ELSE NULL END WHERE id=:id""",
                        {"s": "dead" if dead else "failed", "e": traceback.format_exc()[-4000:], "b": backoff, "id": job["id"]},
                    )
            except asyncio.CancelledError:
                return
            except Exception as e:  # noqa: BLE001
                log.error("job loop error on %s: %s", queue, e)
                await asyncio.sleep(1.0)
