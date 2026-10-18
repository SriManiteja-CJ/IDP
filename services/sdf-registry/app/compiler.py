"""Rule-compiler agent: turns a plain-language SDF condition into a DSL expression.

The agent assembles the authoring context (document roles and their extractable fields,
application fields, parameters, reference lists, function catalog), asks the LLM for an
expression, then validates it (parser + symbol check). If the LLM is unavailable or its
proposal does not validate, a pattern-based heuristic compiler is tried. Proposals are
never applied automatically - an SDF author reviews and saves them (human in the loop)."""
from __future__ import annotations

import re

from idp_common.agents import Agent, AgentContext, AgentResult
from idp_common.dsl import ParseError, function_catalog, parse, referenced_symbols
from idp_common.llm import LLMClient, LLMUnavailable

SYSTEM = """You translate business rules of UAQ government services into a small expression language.
Grammar: doc('ROLE').field, app.field, app.applicant.name_en | emirates_id | trade_license_no | nationality | date_of_birth,
==, !=, <, <=, >, >=, IN, NOT IN, AND, OR, NOT, 'X -> Y' (Y applies only when X is true), lists [..],
parameters Pnn, reference lists Lnn, submission_date, and the functions listed by the user.
The expression must evaluate to true when the rule PASSES. Use only the document roles, fields, app fields,
parameters, lists and functions provided. Return JSON: {"expression": "...", "rationale": "...", "confidence": 0..1}."""


def validate_expression(expr: str, ctx: dict) -> dict:
    out = {"valid": False, "errors": [], "warnings": [], "symbols": {}}
    try:
        ast = parse(expr)
    except ParseError as e:
        out["errors"].append(f"parse error: {e}")
        return out
    sym = referenced_symbols(ast)
    out["symbols"] = {k: sorted(v) for k, v in sym.items()}
    roles = ctx.get("roles", {})
    for r in sym["docs"]:
        if r not in roles:
            out["errors"].append(f"unknown document role {r}")
    for f in re.findall(r"doc\('([A-Z0-9_]+)'\)\.([a-z_][a-z0-9_]*)", expr):
        role, field = f
        if role in roles and roles[role] and field not in roles[role] and field not in (
                "attached", "count", "doc_type", "confidence", "text", "pages", "stamp", "signature", "qr", "issuer", "tamper_score"):
            out["warnings"].append(f"field {field} is not defined for document type of {role}")
    app_fields = set(ctx.get("app_fields", []))
    for a in sym["app"]:
        top = a.split(".")[0]
        if top != "applicant" and top not in app_fields:
            out["warnings"].append(f"app.{a} is not an application field of this service")
    for p in sym["params"]:
        if p not in ctx.get("params", []):
            out["errors"].append(f"unknown parameter {p}")
    for li in sym["lists"]:
        if li not in ctx.get("lists", []):
            out["errors"].append(f"unknown list {li}")
    known = {f["name"] for f in function_catalog()}
    for fn in sym["functions"]:
        if fn.lower() not in known:
            out["errors"].append(f"unknown function {fn}()")
    out["valid"] = not out["errors"]
    return out


def heuristic_compile(condition: str, ctx: dict) -> str | None:
    c = condition.strip()
    roles = ctx.get("roles", {})
    lists = re.findall(r"\b(L\d{2})\b", c)
    params = re.findall(r"\b(P\d{2})\b", c)

    def role_with(field: str) -> str | None:
        for r, fields in roles.items():
            if field in fields:
                return r
        return None

    m = re.search(r"decision is '([a-z_ ]+)'", c, re.I)
    if m:
        cands = [r for r in roles if "NOC" in r or "APPROVAL" in r or "COMPLETION" in r]
        if cands:
            return " AND ".join(f"doc('{r}').decision == '{m.group(1)}'" for r in cands)
    if lists and "activit" in c.lower():
        r = role_with("activities")
        if r:
            return f"contains_any(doc('{r}').activities, {lists[0]})"
    if lists and "vehicle type" in c.lower():
        r = role_with("vehicle_type")
        if r:
            return f"doc('{r}').vehicle_type IN {lists[0]}"
    m = re.search(r"app\.([a-z_]+) (?:exists in|is an approved|is a valid).*register", c, re.I)
    if m:
        reg = "permits" if "permit" in c.lower() else "licences" if "licen" in c.lower() else "land" if "land" in c.lower() else None
        if reg:
            return f"register('{reg}', app.{m.group(1)}).status == 'active'"
    if re.search(r"owner .*= applicant|applicant is the owner|owner = applicant", c, re.I):
        r = role_with("owner_name")
        if r:
            return f"owner_matches(doc('{r}'), app.applicant)"
    if params and re.search(r"at least|at most|no more than|minimum|maximum", c, re.I):
        return None
    return None


class RuleCompilerAgent(Agent):
    name = "rule_compiler"
    title = "Rule compiler"
    description = "Proposes a validated DSL expression for a plain-language SDF rule (author reviews before saving)."

    def __init__(self, llm: LLMClient | None) -> None:
        super().__init__()
        self.llm = llm

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = ctx.state
        condition, auth_ctx = st["condition"], st["authoring_context"]
        proposal, method, rationale, conf = None, "heuristic", "", 0.0
        if self.llm is not None:
            user = (
                f"Rule {st.get('rule_id')} (class {st.get('class')}, on fail {st.get('on_fail')}):\n{condition}\n\n"
                f"Document roles and fields: {auth_ctx['roles']}\nApplication fields: {auth_ctx['app_fields']}\n"
                f"Parameters: {auth_ctx['param_names']}\nReference lists: {auth_ctx['list_names']}\n"
                f"Functions: {[f['doc'] for f in function_catalog()]}"
            )
            try:
                data, _ = await self.llm.json([{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
                                              purpose="sdf.rule_compiler", max_tokens=600)
                if isinstance(data, dict) and data.get("expression") and not data.get("_mock"):
                    proposal, method = data["expression"], "llm"
                    rationale, conf = data.get("rationale", ""), float(data.get("confidence") or 0.5)
            except (LLMUnavailable, ValueError) as e:
                rationale = f"LLM unavailable ({e}); heuristic used"
        validation = validate_expression(proposal, auth_ctx) if proposal else {"valid": False, "errors": ["no LLM proposal"]}
        if not validation["valid"]:
            h = heuristic_compile(condition, auth_ctx)
            if h:
                hv = validate_expression(h, auth_ctx)
                if hv["valid"]:
                    proposal, validation, method = h, hv, "heuristic"
                    rationale = rationale or "pattern-based translation"
                    conf = 0.6
        st["result"] = {"expression": proposal if validation.get("valid") else None, "candidate": proposal, "method": method,
                        "rationale": rationale, "confidence": conf, "validation": validation}
        ok = bool(validation.get("valid"))
        return AgentResult("ok" if ok else "warning", "expression proposed" if ok else "no valid expression; keep LLM evaluation",
                           {"method": method, "valid": ok})
