"""Lightweight agent runtime: agents, tools, and a traced DAG executor.

* An ``Agent`` has a name, a role description and an async ``run(ctx)`` that reads from and
  writes to the shared blackboard (``ctx.state``). Agents may call tools (``ctx.tool``) and
  the LLM (through ``idp_common.llm``); every call becomes a child span.
* An ``AgentGraph`` wires agents into a DAG (dependencies, conditions, fan-out, optional
  nodes, timeouts). Independent nodes run concurrently. ``describe()`` returns the graph for
  the dashboard's visual flow, and each node execution is recorded as an ``agent`` span, so
  the dashboard can colour the graph per application.
* New agents are registered with ``@register_agent`` and referenced by name from pipeline
  definitions stored in the SDF, so pipelines are configurable without code changes.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .tracing import Tracer

log = logging.getLogger("idp.agents")

AGENT_REGISTRY: dict[str, type["Agent"]] = {}


def register_agent(cls: type["Agent"]) -> type["Agent"]:
    AGENT_REGISTRY[cls.name] = cls
    return cls


@dataclass
class AgentResult:
    status: str = "ok"  # ok | error | skipped | warning
    summary: str = ""
    output: dict = field(default_factory=dict)
    metrics: dict = field(default_factory=dict)


class AgentContext:
    def __init__(self, tracer: Tracer, state: dict | None = None, services: dict | None = None) -> None:
        self.tracer = tracer
        self.state: dict[str, Any] = state if state is not None else {}
        self.services: dict[str, Any] = services or {}
        self.node_results: dict[str, AgentResult] = {}

    def svc(self, name: str):
        return self.services[name]

    async def tool(self, name: str, coro_factory: Callable[[], Awaitable[Any]], input: Any = None, **attrs) -> Any:
        async with self.tracer.span(f"tool.{name}", kind="tool", input=input, attributes=attrs) as sp:
            out = await coro_factory()
            sp.set_output(out if isinstance(out, (dict, list, str, int, float, bool)) or out is None else str(out))
            return out


class Agent:
    name: str = "agent"
    title: str = "Agent"
    description: str = ""
    check_class: str | None = None  # BRD check class (C0..C7) this agent implements
    version: str = "1.0"

    def __init__(self, **config) -> None:
        self.config = config

    async def run(self, ctx: AgentContext) -> AgentResult:  # pragma: no cover - interface
        raise NotImplementedError


@dataclass
class Node:
    id: str
    agent: Agent
    depends_on: list[str] = field(default_factory=list)
    condition: Callable[[AgentContext], bool] | None = None
    optional: bool = False
    timeout_s: float = 120.0
    label: str = ""


@dataclass
class NodeRun:
    node_id: str
    status: str = "pending"  # pending | running | ok | error | skipped | warning
    started_at: float | None = None
    duration_ms: float | None = None
    summary: str = ""
    error: str | None = None
    span_id: str | None = None


class AgentGraph:
    def __init__(self, name: str, nodes: list[Node], title: str = "") -> None:
        self.name = name
        self.title = title or name
        self.nodes = {n.id: n for n in nodes}
        self._validate()

    def _validate(self) -> None:
        for n in self.nodes.values():
            for d in n.depends_on:
                if d not in self.nodes:
                    raise ValueError(f"{self.name}: node {n.id} depends on unknown node {d}")
        seen, stack = set(), set()

        def visit(i: str) -> None:
            if i in stack:
                raise ValueError(f"{self.name}: cycle at {i}")
            if i in seen:
                return
            stack.add(i)
            for d in self.nodes[i].depends_on:
                visit(d)
            stack.discard(i)
            seen.add(i)

        for i in self.nodes:
            visit(i)

    def describe(self) -> dict:
        layers = self._layers()
        return {
            "graph": self.name,
            "title": self.title,
            "nodes": [
                {
                    "id": n.id,
                    "label": n.label or n.agent.title,
                    "agent": n.agent.name,
                    "description": n.agent.description,
                    "check_class": n.agent.check_class,
                    "optional": n.optional,
                    "layer": layers[n.id],
                    "conditional": n.condition is not None,
                }
                for n in self.nodes.values()
            ],
            "edges": [{"from": d, "to": n.id} for n in self.nodes.values() for d in n.depends_on],
        }

    def _layers(self) -> dict[str, int]:
        memo: dict[str, int] = {}

        def depth(i: str) -> int:
            if i not in memo:
                deps = self.nodes[i].depends_on
                memo[i] = 0 if not deps else 1 + max(depth(d) for d in deps)
            return memo[i]

        return {i: depth(i) for i in self.nodes}

    async def run(self, ctx: AgentContext, span_name: str | None = None, **span_kw) -> dict[str, NodeRun]:
        runs = {i: NodeRun(i) for i in self.nodes}
        done: dict[str, asyncio.Event] = {i: asyncio.Event() for i in self.nodes}

        async def exec_node(node: Node) -> None:
            for d in node.depends_on:
                await done[d].wait()
            r = runs[node.id]
            blocked = [d for d in node.depends_on if runs[d].status in ("error",) and not self.nodes[d].optional]
            if blocked:
                r.status, r.summary = "skipped", f"upstream failed: {', '.join(blocked)}"
                done[node.id].set()
                return
            if node.condition is not None and not node.condition(ctx):
                r.status, r.summary = "skipped", "condition not met"
                async with ctx.tracer.span(f"agent.{node.agent.name}", kind="agent",
                                           attributes={"graph": self.name, "node_id": node.id, "skipped": True}) as sp:
                    sp.status = "skipped"
                done[node.id].set()
                return
            r.status, r.started_at = "running", time.time()
            t0 = time.perf_counter()
            try:
                async with ctx.tracer.span(
                    f"agent.{node.agent.name}", kind="agent",
                    attributes={"graph": self.name, "node_id": node.id, "agent": node.agent.name,
                                "check_class": node.agent.check_class, "agent_version": node.agent.version},
                ) as sp:
                    r.span_id = sp.span_id
                    res = await asyncio.wait_for(node.agent.run(ctx), timeout=node.timeout_s)
                    sp.set(result_status=res.status, **{f"m_{k}": v for k, v in res.metrics.items()})
                    sp.set_output({"summary": res.summary, **({"output": res.output} if res.output else {})})
                    if res.status == "error":
                        sp.fail(res.summary)
                    elif res.status == "warning":
                        sp.status = "warning"
                ctx.node_results[node.id] = res
                r.status, r.summary = res.status, res.summary
            except asyncio.TimeoutError:
                r.status, r.error = "error", f"timeout after {node.timeout_s}s"
                log.warning("%s.%s timed out", self.name, node.id)
            except Exception as e:  # noqa: BLE001
                r.status, r.error = "error", f"{type(e).__name__}: {e}"
                log.exception("%s.%s failed", self.name, node.id)
            finally:
                r.duration_ms = round((time.perf_counter() - t0) * 1000, 2)
                done[node.id].set()

        async def run_all() -> None:
            await asyncio.gather(*(exec_node(n) for n in self.nodes.values()))

        if span_name:
            async with ctx.tracer.span(span_name, kind="graph", attributes={"graph": self.name}, **span_kw) as sp:
                await run_all()
                failed = [i for i, r in runs.items() if r.status == "error" and not self.nodes[i].optional]
                sp.set(nodes=len(runs), failed=failed)
                if failed:
                    sp.fail(f"failed nodes: {failed}")
        else:
            await run_all()
        ctx.state.setdefault("_graph_runs", {})[self.name] = {i: r.__dict__ for i, r in runs.items()}
        return runs
