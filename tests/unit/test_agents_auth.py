"""Agent runtime (DAG execution, parallelism, failure isolation, tracing) and auth primitives (FR-028)."""
import asyncio
import sys
from pathlib import Path

import pytest

from idp_common.agents import Agent, AgentContext, AgentGraph, AgentResult, Node
from idp_common.tracing import Tracer, redact

ROOT = Path(__file__).resolve().parents[2]
from conftest import svc_import

crypto = svc_import("auth-service", "app.crypto")


class Rec(Agent):
    def __init__(self, name, delay=0.0, fail=False):
        super().__init__()
        self.name, self.title, self.delay, self.fail = name, name, delay, fail

    async def run(self, ctx):
        ctx.state.setdefault("order", []).append(f"start:{self.name}")
        await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("boom")
        ctx.state["order"].append(f"end:{self.name}")
        return AgentResult("ok", self.name)


async def test_dag_runs_dependencies_first_and_parallel_branches_concurrently():
    g = AgentGraph("t", [Node("a", Rec("a")), Node("b", Rec("b", 0.05), ["a"]), Node("c", Rec("c", 0.05), ["a"]), Node("d", Rec("d"), ["b", "c"])])
    ctx = AgentContext(Tracer("test", None))
    t0 = asyncio.get_event_loop().time()
    runs = await g.run(ctx)
    assert all(r.status == "ok" for r in runs.values())
    o = ctx.state["order"]
    assert o.index("end:a") < o.index("start:b") and o.index("end:b") < o.index("start:d") and o.index("end:c") < o.index("start:d")
    assert asyncio.get_event_loop().time() - t0 < 0.095  # b and c overlapped


async def test_failure_skips_dependents_but_not_optional_paths():
    g = AgentGraph("t", [Node("a", Rec("a")), Node("x", Rec("x", fail=True), ["a"]), Node("y", Rec("y"), ["x"]),
                         Node("opt", Rec("opt", fail=True), ["a"], optional=True), Node("z", Rec("z"), ["opt"])])
    runs = await g.run(AgentContext(Tracer("test", None)))
    assert runs["x"].status == "error" and runs["y"].status == "skipped"
    assert runs["z"].status == "ok"  # optional failure does not block


def test_cycle_rejected_and_layers():
    with pytest.raises(ValueError):
        AgentGraph("c", [Node("a", Rec("a"), ["b"]), Node("b", Rec("b"), ["a"])])
    d = AgentGraph("t", [Node("a", Rec("a")), Node("b", Rec("b"), ["a"])]).describe()
    assert {n["id"]: n["layer"] for n in d["nodes"]} == {"a": 0, "b": 1} and d["edges"] == [{"from": "a", "to": "b"}]


def test_trace_payload_redacts_emirates_id():
    out = redact({"id": "784-1985-1234567-1", "n": "x"})
    assert "1234567" not in str(out)


def test_password_hashing_and_pkce():
    h = crypto.hash_password("S3cret!pass")
    assert crypto.verify_password("S3cret!pass", h) and not crypto.verify_password("wrong", h)
    import base64
    import hashlib

    verifier = "a" * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert crypto.pkce_ok(verifier, challenge, "S256") and not crypto.pkce_ok("b" * 64, challenge, "S256")


def test_signing_key_encrypted_at_rest():
    kid, pem, jwk = crypto.new_rsa_key()
    enc = crypto.encrypt("kek", pem)
    assert b"PRIVATE KEY" not in enc.encode() and crypto.decrypt("kek", enc) == pem and jwk["kid"] == kid
