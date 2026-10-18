"""Async, three-valued evaluator with confidence and evidence propagation.

Every intermediate value is a ``V``: the python value, the minimum confidence of the
evidence it was derived from, an ``unknown`` flag (missing / unreadable / grey-band /
register unavailable) and the evidence trail ({doc_role, field, value, page, bbox}).

Rule status mapping (BRD 10.8):
    implication premise false           -> NOT_APPLICABLE
    true  and confidence >= threshold   -> PASS
    false and confidence >= threshold   -> FAIL
    unknown, or below threshold         -> UNCERTAIN  (always REFER)
    depends only on a missing document  -> NOT_APPLICABLE (completeness rule G05/G06 reports it)
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..textmatch import fuzzy_in, normalise
from ..validators import parse_date, parse_number
from .parser import parse


@dataclass
class V:
    value: Any = None
    conf: float = 1.0
    unknown: bool = False
    evidence: list = field(default_factory=list)
    reason: str | None = None

    @staticmethod
    def unk(reason: str, evidence: list | None = None, conf: float = 0.0) -> "V":
        return V(None, conf, True, list(evidence or []), reason)


def merge(*vs: V) -> tuple[float, list]:
    conf = min((v.conf for v in vs), default=1.0)
    ev: list = []
    for v in vs:
        for e in v.evidence:
            if e not in ev:
                ev.append(e)
    return conf, ev


def reason_of(*vs: V) -> str | None:
    for v in vs:
        if v.unknown and v.reason:
            return v.reason
    return None


# --------------------------------------------------------------------------- document model
@dataclass
class FieldVal:
    value: Any
    confidence: float = 1.0
    page: int | None = None
    bbox: list | None = None
    source: str = "extraction"


@dataclass
class DocFile:
    attachment_id: str
    role: str
    doc_type_id: str
    file_name: str = ""
    fields: dict[str, FieldVal] = field(default_factory=dict)
    classification_confidence: float = 1.0
    text: str = ""
    pages: int = 1
    language: str = ""
    stamp: dict = field(default_factory=dict)
    signature: dict = field(default_factory=dict)
    qr: dict = field(default_factory=dict)
    tamper_score: float | None = None
    issuer: str | None = None
    meta: dict = field(default_factory=dict)

    def get(self, name: str) -> V:
        fv = self.fields.get(name)
        if fv is None or fv.value in (None, "", []):
            return V.unk(f"field_not_extracted:{self.role}.{name}",
                         [{"doc_role": self.role, "attachment_id": self.attachment_id, "field": name, "value": None}])
        return V(fv.value, fv.confidence, False, [{
            "doc_role": self.role, "attachment_id": self.attachment_id, "field": name, "value": fv.value,
            "page": fv.page, "bbox": fv.bbox, "confidence": fv.confidence,
        }])


@dataclass
class DocView:
    role: str
    files: list[DocFile] = field(default_factory=list)

    @property
    def attached(self) -> bool:
        return bool(self.files)


SPECIAL_DOC_ATTRS = {"attached", "count", "doc_type", "confidence", "text", "pages", "stamp", "signature", "qr",
                     "tamper_score", "issuer", "language", "file_name"}


# --------------------------------------------------------------------------- context
RegisterFn = Callable[[str, Any], Awaitable[dict | None]]
LLMFn = Callable[[str, dict], Awaitable[dict]]


class RegisterUnavailable(RuntimeError):
    pass


@dataclass
class EvalContext:
    app: dict
    submission_date: dt.date
    params: dict = field(default_factory=dict)
    lists: dict = field(default_factory=dict)
    docs: dict[str, DocView] = field(default_factory=dict)
    register: RegisterFn | None = None
    llm: LLMFn | None = None
    match_min: float = 0.90
    grey_min: float = 0.75
    calls: list = field(default_factory=list)  # tool / register / llm calls made (for tracing)

    def doc(self, role: str) -> DocView:
        return self.docs.get(role) or DocView(role)


@dataclass
class RuleOutcome:
    status: str  # PASS | FAIL | UNCERTAIN | NOT_APPLICABLE
    confidence: float
    evidence: list
    reason: str | None = None
    value: Any = None


# --------------------------------------------------------------------------- coercion helpers
def truthy(v: Any) -> bool | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("y", "yes", "true", "1", "pass", "passed", "approved", "valid", "active", "نعم"):
            return True
        if s in ("n", "no", "false", "0", "fail", "failed", "rejected", "invalid", "inactive", "", "لا"):
            return False
        return True
    if isinstance(v, (list, dict, DocView)):
        return bool(v.files) if isinstance(v, DocView) else bool(v)
    return bool(v)


def _as_comparable(a: Any, b: Any):
    """Coerce a pair for ordering / equality: dates, then numbers, then normalised strings."""
    if isinstance(a, (dt.date, dt.datetime)) or isinstance(b, (dt.date, dt.datetime)):
        da, db = parse_date(a), parse_date(b)
        if da and db:
            return da, db
    if isinstance(a, bool) or isinstance(b, bool):
        ta, tb = truthy(a), truthy(b)
        return ta, tb
    na, nb = parse_number(a) if not isinstance(a, (list, dict)) else None, parse_number(b) if not isinstance(b, (list, dict)) else None
    if na is not None and nb is not None and (isinstance(a, (int, float)) or isinstance(b, (int, float))):
        return na, nb
    if isinstance(a, str) and isinstance(b, str):
        da, db = parse_date(a), parse_date(b)
        if da and db and any(c.isdigit() for c in a) and any(c.isdigit() for c in b) and len(a) >= 8 and len(b) >= 8:
            return da, db
        if na is not None and nb is not None and a.replace(",", "").replace(".", "", 1).strip().lstrip("-").isdigit() \
                and b.replace(",", "").replace(".", "", 1).strip().lstrip("-").isdigit():
            return na, nb
        return normalise(a) or a.strip().lower(), normalise(b) or b.strip().lower()
    return a, b


def compare(op: str, a: Any, b: Any) -> bool | None:
    if a is None or b is None:
        if op == "==":
            return a is None and b is None
        if op == "!=":
            return not (a is None and b is None)
        return None
    x, y = _as_comparable(a, b)
    try:
        if op == "==":
            return x == y
        if op == "!=":
            return x != y
        if op == "<":
            return x < y
        if op == "<=":
            return x <= y
        if op == ">":
            return x > y
        if op == ">=":
            return x >= y
    except TypeError:
        return None
    return None


def membership(item: Any, coll: Any) -> tuple[bool | None, float]:
    if item is None:
        return None, 0.0
    if isinstance(coll, dict):
        coll = list(coll.keys())
    if not isinstance(coll, (list, tuple, set)):
        coll = [coll]
    items = item if isinstance(item, (list, tuple)) else [item]
    best = 0.0
    hit_all = False
    for it in items:
        if isinstance(it, (int, float)) and all(isinstance(c, (int, float)) for c in coll):
            if it in coll:
                return True, 1.0
            continue
        hit, sc, _ = fuzzy_in(str(it), [str(c) for c in coll])
        best = max(best, sc)
        if hit:
            hit_all = True
            break
    return hit_all, best


# --------------------------------------------------------------------------- evaluation
async def evaluate(node, ctx: EvalContext) -> V:
    from .functions import FUNCTIONS, LAZY  # local import (cycle)

    t = node[0]
    if t == "num":
        return V(node[1])
    if t == "str":
        return V(node[1])
    if t == "bool":
        return V(node[1])
    if t == "null":
        return V(None)
    if t == "list":
        vals = [await evaluate(x, ctx) for x in node[1]]
        conf, ev = merge(*vals)
        unk = any(v.unknown for v in vals)
        return V([v.value for v in vals], conf, unk, ev, reason_of(*vals))
    if t == "ident":
        return resolve_ident(node[1], ctx)
    if t == "attr":
        base = await evaluate(node[1], ctx)
        return get_attr(base, node[2], ctx)
    if t == "index":
        base = await evaluate(node[1], ctx)
        idx = await evaluate(node[2], ctx)
        if base.unknown or idx.unknown:
            return V.unk(reason_of(base, idx) or "unknown_index", *[merge(base, idx)[1]])
        try:
            val = base.value[idx.value]
        except (KeyError, IndexError, TypeError):
            return V.unk("index_out_of_range", base.evidence)
        return V(val, base.conf, False, base.evidence)
    if t == "call":
        name = node[1].lower()
        fn = FUNCTIONS.get(name)
        if fn is None:
            raise ValueError(f"unknown function {node[1]}()")
        if name in LAZY:
            return await fn(ctx, node[2])
        args = [await evaluate(a, ctx) for a in node[2]]
        return await fn(ctx, args)
    if t == "unop":
        a = await evaluate(node[2], ctx)
        if node[1] == "NOT":
            if a.unknown:
                return a
            tv = truthy(a.value)
            return V(None if tv is None else not tv, a.conf, tv is None, a.evidence, a.reason)
        if node[1] == "-":
            n = parse_number(a.value)
            return V(-n if n is not None else None, a.conf, a.unknown or n is None, a.evidence, a.reason)
    if t == "imply":
        prem = await evaluate(node[1], ctx)
        if prem.unknown:
            return V(None, prem.conf, True, prem.evidence, prem.reason or "premise_unknown")
        if not truthy(prem.value):
            return V("__NA__", prem.conf, False, prem.evidence, "premise_false")
        concl = await evaluate(node[2], ctx)
        conf, ev = merge(prem, concl)
        return V(concl.value, conf, concl.unknown, ev, concl.reason)
    if t == "binop":
        op = node[1]
        if op in ("AND", "OR"):
            a = await evaluate(node[2], ctx)
            ta = None if a.unknown else truthy(a.value)
            if op == "AND" and ta is False:
                return V(False, a.conf, False, a.evidence)
            if op == "OR" and ta is True:
                return V(True, a.conf, False, a.evidence)
            b = await evaluate(node[3], ctx)
            tb = None if b.unknown else truthy(b.value)
            conf, ev = merge(a, b)
            if op == "AND":
                if tb is False:
                    return V(False, b.conf, False, b.evidence)
                if ta is None or tb is None:
                    return V(None, conf, True, ev, reason_of(a, b))
                return V(True, conf, False, ev)
            if tb is True:
                return V(True, b.conf, False, b.evidence)
            if ta is None or tb is None:
                return V(None, conf, True, ev, reason_of(a, b))
            return V(False, conf, False, ev)
        a = await evaluate(node[2], ctx)
        b = await evaluate(node[3], ctx)
        conf, ev = merge(a, b)
        if a.unknown or b.unknown:
            return V(None, conf, True, ev, reason_of(a, b))
        if op in ("==", "!=", "<", "<=", ">", ">="):
            r = compare(op, a.value, b.value)
            return V(r, conf, r is None, ev, None if r is not None else "not_comparable")
        if op == "~=":
            from .functions import _name_match_values

            return _name_match_values(a, b, ctx)
        if op in ("IN", "NOT IN"):
            r, _ = membership(a.value, b.value)
            if r is None:
                return V(None, conf, True, ev, "membership_unknown")
            return V(r if op == "IN" else not r, conf, False, ev)
        if op in ("+", "-", "*", "/", "%"):
            if op in ("+", "-") and isinstance(parse_date(a.value) if isinstance(a.value, (str, dt.date)) else None, dt.date) \
                    and isinstance(b.value, (int, float)):
                d = parse_date(a.value)
                return V(d + dt.timedelta(days=b.value if op == "+" else -b.value), conf, False, ev)
            x, y = parse_number(a.value), parse_number(b.value)
            if x is None or y is None:
                return V(None, conf, True, ev, "not_numeric")
            try:
                r = {"+": x + y, "-": x - y, "*": x * y, "/": x / y if y else None, "%": x % y if y else None}[op]
            except ZeroDivisionError:
                r = None
            return V(r, conf, r is None, ev)
    raise ValueError(f"cannot evaluate node {t}")


def resolve_ident(name: str, ctx: EvalContext) -> V:
    if name == "app":
        return V(ctx.app)
    if name in ("submission_date", "today"):
        return V(ctx.submission_date)
    if name in ctx.params:
        return V(ctx.params[name])
    if name in ctx.lists:
        return V(ctx.lists[name])
    if name.upper() in ctx.params:
        return V(ctx.params[name.upper()])
    # bare identifiers inside expressions like `vehicle_type IN L14` are treated as literals
    return V(name)


def get_attr(base: V, name: str, ctx: EvalContext) -> V:
    if base.unknown:
        return base
    obj = base.value
    if obj is None:
        # e.g. register('permits', x).status when x is not in the register -> null, not unknown
        return V(None, base.conf, False, base.evidence, "null_record")
    if isinstance(obj, DocView):
        if name == "attached":
            return V(obj.attached)
        if name == "count":
            return V(len(obj.files))
        if not obj.files:
            return V.unk(f"missing_document:{obj.role}", [{"doc_role": obj.role, "field": name, "value": None}])
        return get_attr(V(obj.files[0], base.conf, False, base.evidence), name, ctx)
    if isinstance(obj, DocFile):
        if name in SPECIAL_DOC_ATTRS and name not in obj.fields:
            ev = [{"doc_role": obj.role, "attachment_id": obj.attachment_id, "field": f"@{name}"}]
            if name == "doc_type":
                return V(obj.doc_type_id, obj.classification_confidence, False, ev)
            if name == "confidence":
                return V(obj.classification_confidence, 1.0, False, ev)
            if name == "text":
                return V(obj.text, 1.0, False, ev)
            if name == "pages":
                return V(obj.pages, 1.0, False, ev)
            if name in ("stamp", "signature"):
                d = getattr(obj, name) or {}
                if "present" not in d:
                    return V.unk(f"{name}_not_analysed", ev)
                return V(bool(d.get("present")), float(d.get("confidence", 1.0)), False, ev)
            if name == "qr":
                return V(obj.qr or {}, 1.0, False, ev)
            if name == "tamper_score":
                return V(obj.tamper_score, 1.0, obj.tamper_score is None, ev)
            if name == "issuer":
                return V(obj.issuer, 0.9, obj.issuer is None, ev, None if obj.issuer else "issuer_not_found")
            if name == "language":
                return V(obj.language, 1.0, False, ev)
            if name == "file_name":
                return V(obj.file_name, 1.0, False, ev)
        return obj.get(name)
    if isinstance(obj, dict):
        if name in obj:
            val = obj[name]
            ev = list(base.evidence)
            if base is not None and obj is ctx.app:
                ev = [{"source": "application", "field": name, "value": val}]
            if val in (None, ""):
                return V.unk(f"app_field_missing:{name}" if obj is ctx.app else f"field_missing:{name}", ev, base.conf)
            return V(val, base.conf, False, ev)
        if obj is ctx.app:
            applicant = ctx.app.get("applicant") or {}
            if name in applicant:
                return V(applicant[name], 1.0, False, [{"source": "application", "field": f"applicant.{name}", "value": applicant[name]}])
            return V.unk(f"app_field_missing:{name}", [{"source": "application", "field": name, "value": None}], 1.0)
        return V.unk(f"field_missing:{name}", base.evidence, base.conf)
    if isinstance(obj, list):
        vals = [get_attr(V(o, base.conf, False, base.evidence), name, ctx) for o in obj]
        conf, ev = merge(*vals) if vals else (base.conf, base.evidence)
        return V([v.value for v in vals], conf, any(v.unknown for v in vals), ev)
    return V.unk(f"no_attribute:{name}", base.evidence)


async def evaluate_rule(expr: str, ctx: EvalContext, threshold: float = 0.85) -> RuleOutcome:
    ast = parse(expr)
    v = await evaluate(ast, ctx)
    if v.value == "__NA__":
        return RuleOutcome("NOT_APPLICABLE", v.conf, v.evidence, v.reason)
    if v.unknown:
        reason = v.reason or "unknown"
        if reason.startswith("missing_document:"):
            return RuleOutcome("NOT_APPLICABLE", 1.0, v.evidence, reason)
        return RuleOutcome("UNCERTAIN", v.conf, v.evidence, reason)
    tv = truthy(v.value)
    if tv is None:
        return RuleOutcome("UNCERTAIN", v.conf, v.evidence, "indeterminate")
    if v.conf < threshold:
        return RuleOutcome("UNCERTAIN", v.conf, v.evidence, f"confidence {v.conf:.2f} below threshold {threshold:.2f}", tv)
    return RuleOutcome("PASS" if tv else "FAIL", v.conf, v.evidence, v.reason, tv)
