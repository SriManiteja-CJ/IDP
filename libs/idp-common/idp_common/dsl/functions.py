"""Built-in functions of the rule expression language.

New functions are registered with ``@fn("name", doc="...")`` - this is the extension point
for adding new check types without touching the evaluator. The catalog is exposed by the
sdf-registry so SDF authors (and the rule-compiler agent) know what is available.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any, Awaitable, Callable

from ..textmatch import fuzzy_in, match_status, name_similarity, norm_id
from ..validators import eid_valid, iban_valid, months_between, parse_date, parse_number, years_between
from .evaluator import DocFile, DocView, EvalContext, RegisterUnavailable, V, evaluate, merge, reason_of, truthy

Fn = Callable[[EvalContext, list], Awaitable[V]]
FUNCTIONS: dict[str, Fn] = {}
DOCS: dict[str, str] = {}
LAZY: set[str] = set()


def fn(name: str, doc: str, lazy: bool = False):
    def deco(f: Fn) -> Fn:
        FUNCTIONS[name] = f
        DOCS[name] = doc
        if lazy:
            LAZY.add(name)
        return f

    return deco


def function_catalog() -> list[dict]:
    return [{"name": k, "doc": DOCS[k]} for k in sorted(FUNCTIONS)]


MISSING_REASONS = ("field_not_extracted", "missing_document", "app_field_missing", "field_missing")


def _files(v: V) -> list[DocFile]:
    if isinstance(v.value, DocView):
        return v.value.files
    if isinstance(v.value, DocFile):
        return [v.value]
    if isinstance(v.value, list):
        return [x for x in v.value if isinstance(x, DocFile)]
    return []


# --------------------------------------------------------------------------- documents
@fn("doc", "doc('ROLE') - the attachment(s) uploaded in slot ROLE; use .field to read extracted fields")
async def _doc(ctx: EvalContext, a: list[V]) -> V:
    role = str(a[0].value)
    return V(ctx.doc(role))


@fn("exists", "exists(x) - document attached / value present (false, not unknown, when missing)", lazy=True)
async def _exists(ctx: EvalContext, nodes: list) -> V:
    v = await evaluate(nodes[0], ctx)
    if isinstance(v.value, DocView):
        return V(v.value.attached, 1.0, False, [{"doc_role": v.value.role, "field": "@attached", "value": v.value.attached}])
    if v.unknown:
        if (v.reason or "").startswith(MISSING_REASONS):
            return V(False, 1.0, False, v.evidence)
        return v
    present = v.value not in (None, "", [], {})
    return V(present, v.conf, False, v.evidence)


@fn("count", "count(doc('ROLE')) or count(list) - number of files / items")
async def _count(ctx: EvalContext, a: list[V]) -> V:
    v = a[0]
    if isinstance(v.value, DocView):
        return V(len(v.value.files))
    if isinstance(v.value, list):
        return V(len(v.value), v.conf, False, v.evidence)
    if v.unknown:
        return v
    return V(0 if v.value in (None, "") else 1)


DATE_FIELDS = ("issue_date", "inspection_date", "date", "report_date", "test_date", "print_datetime", "start_date")


@fn("latest", "latest(doc('ROLE')[, 'date_field']) - most recent file in a multi-file slot")
async def _latest(ctx: EvalContext, a: list[V]) -> V:
    files = _files(a[0])
    if not files:
        return V.unk(f"missing_document:{getattr(a[0].value, 'role', '?')}")
    key = str(a[1].value) if len(a) > 1 else None

    def d(f: DocFile):
        for k in ([key] if key else []) + list(DATE_FIELDS):
            fv = f.fields.get(k)
            if fv and parse_date(fv.value):
                return parse_date(fv.value)
        return dt.date.min

    best = max(files, key=d)
    return V(best, a[0].conf, False, a[0].evidence)


@fn("files", "files(doc('ROLE')) - list of every file in the slot")
async def _filesfn(ctx: EvalContext, a: list[V]) -> V:
    return V(_files(a[0]))


@fn("signed", "signed(doc) - a signature was detected")
async def _signed(ctx: EvalContext, a: list[V]) -> V:
    files = _files(a[0])
    if not files:
        return V.unk("missing_document")
    s = files[0].signature or {}
    if "present" not in s:
        return V.unk("signature_not_analysed")
    return V(bool(s["present"]), float(s.get("confidence", 0.9)), False,
             [{"doc_role": files[0].role, "field": "@signature", "value": s.get("present")}])


@fn("stamped", "stamped(doc) - an official stamp was detected")
async def _stamped(ctx: EvalContext, a: list[V]) -> V:
    files = _files(a[0])
    if not files:
        return V.unk("missing_document")
    s = files[0].stamp or {}
    if "present" not in s:
        return V.unk("stamp_not_analysed")
    return V(bool(s["present"]), float(s.get("confidence", 0.9)), False,
             [{"doc_role": files[0].role, "field": "@stamp", "value": s.get("present")}])


# --------------------------------------------------------------------------- matching
def _name_match_values(a: V, b: V, ctx: EvalContext) -> V:
    conf, ev = merge(a, b)
    if a.unknown or b.unknown:
        return V(None, conf, True, ev, reason_of(a, b))
    left = a.value if isinstance(a.value, list) else [a.value]
    right = b.value if isinstance(b.value, list) else [b.value]
    best = 0.0
    for x in left:
        for y in right:
            if x and y:
                best = max(best, name_similarity(str(x), str(y), strip_legal=True))
    st = match_status(best, ctx.match_min, ctx.grey_min)
    ev = ev + [{"check": "name_similarity", "score": best, "status": st}]
    if st == "GREY":
        return V(None, conf, True, ev, f"name_grey_band:{best:.2f}")
    return V(st == "MATCH", conf, False, ev)


def _names_of(v: V) -> V:
    """Accept a document, an applicant dict or a plain string and return candidate names."""
    val = v.value
    if isinstance(val, (DocView, DocFile)):
        files = _files(v)
        if not files:
            return V.unk(f"missing_document:{getattr(val, 'role', '?')}")
        f = files[0]
        names = []
        ev = []
        for k in ("name_en", "name_ar", "owner_name", "holder_name", "insured_name", "lessee_name", "tenant_name",
                  "applicant_name", "trade_name_en", "trade_name_ar", "legal_name_en", "client_name", "declarant_name",
                  "account_holder", "member_name", "surname"):
            fv = f.fields.get(k)
            if fv and fv.value:
                names.append(str(fv.value))
                ev.append({"doc_role": f.role, "attachment_id": f.attachment_id, "field": k, "value": fv.value,
                           "page": fv.page, "bbox": fv.bbox, "confidence": fv.confidence})
        if f.fields.get("given_names") and f.fields.get("surname"):
            names.append(f"{f.fields['given_names'].value} {f.fields['surname'].value}")
        if not names:
            return V.unk(f"field_not_extracted:{f.role}.name", ev)
        conf = min(e.get("confidence", 1.0) or 1.0 for e in ev) if ev else 1.0
        return V(names, conf, False, ev)
    if isinstance(val, dict):
        names = [val.get(k) for k in ("name_en", "name_ar", "establishment_name", "trade_name_en", "trade_name_ar") if val.get(k)]
        return V(names, v.conf, not names, v.evidence or [{"source": "application", "field": "applicant.name"}],
                 None if names else "app_field_missing:name")
    return v


@fn("name_match", "name_match(a, b) - bilingual fuzzy match; >= P04 match, P05-P04 UNCERTAIN")
async def _name_match(ctx: EvalContext, a: list[V]) -> V:
    return _name_match_values(_names_of(a[0]), _names_of(a[1]), ctx)


@fn("name_sim", "name_sim(a, b) - bilingual similarity score 0..1")
async def _name_sim(ctx: EvalContext, a: list[V]) -> V:
    x, y = _names_of(a[0]), _names_of(a[1])
    conf, ev = merge(x, y)
    if x.unknown or y.unknown:
        return V(None, conf, True, ev, reason_of(x, y))
    xs = x.value if isinstance(x.value, list) else [x.value]
    ys = y.value if isinstance(y.value, list) else [y.value]
    return V(max(name_similarity(str(p), str(q), True) for p in xs for q in ys), conf, False, ev)


@fn("all_names_match", "all_names_match([a, b, c]) - every name matches the first")
async def _all_names(ctx: EvalContext, a: list[V]) -> V:
    items = a[0].value if len(a) == 1 and isinstance(a[0].value, list) else [x.value for x in a]
    vs = [_names_of(V(i)) for i in items]
    if len(vs) < 2:
        return V(True)
    results = [_name_match_values(vs[0], v, ctx) for v in vs[1:]]
    conf, ev = merge(*results)
    if any(r.value is False for r in results):
        return V(False, conf, False, ev)
    if any(r.unknown for r in results):
        return V(None, conf, True, ev, reason_of(*results))
    return V(True, conf, False, ev)


ID_FIELDS = ("id_number", "passport_no", "owner_id", "owner_id_or_tl", "member_id_or_passport", "principal_id",
             "neighbor_id_number", "deceased_id", "license_no", "trade_license_no")


def _ids_of(v: V) -> V:
    val = v.value
    if isinstance(val, (DocView, DocFile)):
        files = _files(v)
        if not files:
            return V.unk(f"missing_document:{getattr(val, 'role', '?')}")
        f = files[0]
        ids, ev = [], []
        for k in ID_FIELDS:
            fv = f.fields.get(k)
            if fv and fv.value:
                ids.append(norm_id(fv.value))
                ev.append({"doc_role": f.role, "attachment_id": f.attachment_id, "field": k, "value": fv.value,
                           "page": fv.page, "bbox": fv.bbox, "confidence": fv.confidence})
        if not ids:
            return V.unk(f"field_not_extracted:{f.role}.id", ev)
        return V(ids, min(e["confidence"] or 1.0 for e in ev), False, ev)
    if isinstance(val, dict):
        ids = [norm_id(val.get(k)) for k in ("emirates_id", "passport_no", "trade_license_no") if val.get(k)]
        return V(ids, 1.0, not ids, [{"source": "application", "field": "applicant.id", "value": ids}])
    if val is None:
        return v
    return V([norm_id(x) for x in (val if isinstance(val, list) else [val])], v.conf, v.unknown, v.evidence, v.reason)


@fn("id_exact", "id_exact(doc, applicant) - exact Emirates ID / passport / licence number match")
async def _id_exact(ctx: EvalContext, a: list[V]) -> V:
    x, y = _ids_of(a[0]), _ids_of(a[1])
    conf, ev = merge(x, y)
    if x.unknown or y.unknown:
        return V(None, conf, True, ev, reason_of(x, y))
    return V(bool(set(x.value) & set(y.value)), conf, False, ev)


@fn("owner_matches", "owner_matches(doc, app.applicant) - ID exact when available, otherwise bilingual name match")
async def _owner_matches(ctx: EvalContext, a: list[V]) -> V:
    x, y = _ids_of(a[0]), _ids_of(a[1])
    if not x.unknown and not y.unknown:
        conf, ev = merge(x, y)
        if set(x.value) & set(y.value):
            return V(True, conf, False, ev)
    return _name_match_values(_names_of(a[0]), _names_of(a[1]), ctx)


@fn("within_pct", "within_pct(a, b, p) - numeric equality within +/- p percent")
async def _within_pct(ctx: EvalContext, a: list[V]) -> V:
    conf, ev = merge(*a)
    if any(x.unknown for x in a):
        return V(None, conf, True, ev, reason_of(*a))
    x, y, p = parse_number(a[0].value), parse_number(a[1].value), parse_number(a[2].value)
    if x is None or y is None or p is None:
        return V(None, conf, True, ev, "not_numeric")
    base = max(abs(x), abs(y), 1e-9)
    return V(abs(x - y) / base * 100 <= p, conf, False, ev)


@fn("contains_any", "contains_any(list, Lnn) - any element matches the reference list (fuzzy, bilingual)")
async def _contains_any(ctx: EvalContext, a: list[V]) -> V:
    items, ref = a[0], a[1]
    conf, ev = merge(items, ref)
    if items.unknown:
        return items
    vals = items.value if isinstance(items.value, list) else re.split(r"[;,\n|]", str(items.value or ""))
    for it in vals:
        hit, sc, opt = fuzzy_in(str(it), list(ref.value or []))
        if hit:
            return V(True, conf, False, ev + [{"check": "list_match", "item": it, "matched": opt, "score": sc}])
    return V(False, conf, False, ev)


@fn("all_in", "all_in(list, Lnn) - every element is in the reference list")
async def _all_in(ctx: EvalContext, a: list[V]) -> V:
    items, ref = a[0], a[1]
    if items.unknown:
        return items
    vals = items.value if isinstance(items.value, list) else re.split(r"[;,\n|]", str(items.value or ""))
    vals = [v for v in vals if str(v).strip()]
    ok = all(fuzzy_in(str(it), list(ref.value or []))[0] for it in vals) if vals else False
    return V(ok, items.conf, False, items.evidence)


@fn("has_blocked_word", "has_blocked_word(text, Lnn) - any word of the text is on the blocklist (bilingual, token level)")
async def _has_blocked_word(ctx: EvalContext, a: list[V]) -> V:
    if a[0].unknown:
        return a[0]
    from ..textmatch import normalise

    words = set(normalise(str(a[0].value or "")).split()) | set(str(a[0].value or "").lower().split())
    for b in a[1].value or []:
        nb = normalise(str(b))
        if nb and (nb in words or str(b).lower() in words or (" " in nb and nb in normalise(str(a[0].value)))):
            return V(True, a[0].conf, False, a[0].evidence + [{"check": "blocklist", "matched": b}])
    return V(False, a[0].conf, False, a[0].evidence)


@fn("contains", "contains(text, 'substring') - case-insensitive substring")
async def _contains(ctx: EvalContext, a: list[V]) -> V:
    if a[0].unknown:
        return a[0]
    hay = a[0].value
    if isinstance(hay, list):
        hay = " ".join(map(str, hay))
    return V(str(a[1].value).lower() in str(hay or "").lower(), a[0].conf, False, a[0].evidence)


@fn("matches", "matches(x, 'regex') - regular-expression match")
async def _matches(ctx: EvalContext, a: list[V]) -> V:
    if a[0].unknown:
        return a[0]
    return V(bool(re.search(str(a[1].value), str(a[0].value or ""))), a[0].conf, False, a[0].evidence)


# --------------------------------------------------------------------------- registers (INT-03)
@fn("register", "register('name', key) - read-only lookup in a UAQ register (permits, contractors, consultants, "
                "engineers, land, deposits, health_cards, fines, licences, trade_names); null when not found")
async def _register(ctx: EvalContext, a: list[V]) -> V:
    name, key = a[0], a[1]
    if key.unknown:
        return key
    if ctx.register is None:
        return V.unk("register_unavailable")
    try:
        rec = await ctx.register(str(name.value), key.value)
    except RegisterUnavailable as e:
        return V.unk(f"register_unavailable:{e}", key.evidence)
    ctx.calls.append({"type": "register", "register": name.value, "key": key.value, "found": rec is not None})
    ev = key.evidence + [{"source": f"register:{name.value}", "key": key.value, "found": rec is not None}]
    return V(rec, key.conf, False, ev)


@fn("register_exists", "register_exists('name', key) - the key exists in the register")
async def _register_exists(ctx: EvalContext, a: list[V]) -> V:
    v = await _register(ctx, a)
    if v.unknown:
        return v
    return V(v.value is not None, v.conf, False, v.evidence)


# --------------------------------------------------------------------------- AI-assisted checks
async def _llm(ctx: EvalContext, task: str, payload: dict, evidence: list) -> V:
    if ctx.llm is None:
        return V.unk("llm_unavailable", evidence)
    try:
        r = await ctx.llm(task, payload)
    except Exception as e:  # noqa: BLE001
        return V.unk(f"llm_error:{e}", evidence)
    ctx.calls.append({"type": "llm", "task": task, "result": r.get("result"), "confidence": r.get("confidence")})
    res = r.get("result")
    ev = evidence + [{"check": task, "result": res, "confidence": r.get("confidence"), "rationale": r.get("reason")}]
    if res is None:
        return V.unk(r.get("reason") or f"{task}_inconclusive", ev, float(r.get("confidence") or 0))
    return V(res, float(r.get("confidence") or 0.0), False, ev)


@fn("mentions", "mentions(text_or_doc, 'terms') - LLM-assisted semantic check that the text states the terms")
async def _mentions(ctx: EvalContext, a: list[V]) -> V:
    src, terms = a[0], a[1]
    if src.unknown:
        return src
    files = _files(src)
    text = files[0].text if files else str(src.value or "")
    t = str(terms.value)
    # deterministic fast path: every term literally present
    parts = [p.strip().lower() for p in re.split(r"[;,|]", t) if p.strip()]
    if parts and all(p in text.lower() for p in parts):
        return V(True, 0.97, False, src.evidence + [{"check": "mentions", "terms": t, "method": "literal"}])
    return await _llm(ctx, "mentions", {"text": text[:6000], "terms": t}, src.evidence)


@fn("vlm_classify", "vlm_classify(doc, 'label1|label2') - vision-language classification returning a label")
async def _vlm_classify(ctx: EvalContext, a: list[V]) -> V:
    files = _files(a[0])
    if not files:
        return V.unk("missing_document")
    labels = str(a[1].value) if len(a) > 1 else ""
    pre = files[0].meta.get("vlm_labels") or {}
    if labels in pre:
        return V(pre[labels]["label"], float(pre[labels].get("confidence", 0.8)), False, a[0].evidence)
    return await _llm(ctx, "vlm_classify", {"attachment_id": files[0].attachment_id, "labels": labels, "text": files[0].text[:3000]},
                      [{"doc_role": files[0].role, "attachment_id": files[0].attachment_id, "field": "@image"}])


@fn("vlm_scene", "vlm_scene(doc, 'question') - vision-language yes/no question about the image")
async def _vlm_scene(ctx: EvalContext, a: list[V]) -> V:
    files = _files(a[0])
    if not files:
        return V.unk("missing_document")
    return await _llm(ctx, "vlm_scene", {"attachment_id": files[0].attachment_id, "question": str(a[1].value) if len(a) > 1 else "",
                                         "text": files[0].text[:3000]},
                      [{"doc_role": files[0].role, "attachment_id": files[0].attachment_id, "field": "@image"}])


@fn("vlm_content_screen", "vlm_content_screen(doc) - true when no prohibited symbols / words are found")
async def _vlm_screen(ctx: EvalContext, a: list[V]) -> V:
    files = _files(a[0])
    if not files:
        return V.unk("missing_document")
    pre = files[0].meta.get("content_screen")
    if pre is not None:
        return V(bool(pre.get("clean")), float(pre.get("confidence", 0.8)), False,
                 [{"doc_role": files[0].role, "field": "@content_screen", "value": pre}])
    return await _llm(ctx, "content_screen", {"attachment_id": files[0].attachment_id, "text": files[0].text[:3000]},
                      [{"doc_role": files[0].role, "attachment_id": files[0].attachment_id, "field": "@image"}])


# --------------------------------------------------------------------------- validators / utilities
@fn("iban_valid", "iban_valid(x) - ISO 13616 IBAN check (UAE: 23 chars, 'AE', mod-97)")
async def _iban(ctx: EvalContext, a: list[V]) -> V:
    if a[0].unknown:
        return a[0]
    return V(iban_valid(str(a[0].value)), a[0].conf, False, a[0].evidence)


@fn("eid_valid", "eid_valid(x) - Emirates ID format 784-YYYY-NNNNNNN-C with Luhn check digit")
async def _eid(ctx: EvalContext, a: list[V]) -> V:
    if a[0].unknown:
        return a[0]
    return V(eid_valid(str(a[0].value)), a[0].conf, False, a[0].evidence)


LAND_USE = {
    "residential": ["residential", "villa", "house", "housing", "سكني", "annex", "extension", "canopy", "pool", "swimming pool", "boundary wall"],
    "commercial": ["commercial", "shop", "office", "retail", "showroom", "تجاري", "warehouse"],
    "industrial": ["industrial", "factory", "workshop", "warehouse", "صناعي"],
    "mixed": ["residential", "commercial", "mixed", "office", "shop"],
    "agricultural": ["agricultural", "farm", "زراعي", "greenhouse"],
    "investment": ["residential", "commercial", "investment", "building", "استثماري"],
    "government": ["government", "public", "حكومي"],
}


@fn("compatible", "compatible(land_use, use) - land-use compatibility table (TBC with Urban Planning)")
async def _compatible(ctx: EvalContext, a: list[V]) -> V:
    conf, ev = merge(*a)
    if any(x.unknown for x in a):
        return V(None, conf, True, ev, reason_of(*a))
    lu = str(a[0].value).lower()
    use = str(a[1].value).lower()
    for k, allowed in LAND_USE.items():
        if k in lu or any(x in lu for x in allowed[:1]):
            ok = any(x in use or use in x for x in allowed)
            return V(ok, conf, False, ev + [{"check": "land_use_table", "land_use": lu, "use": use, "compatible": ok}])
    return V(None, conf, True, ev, "land_use_not_in_table")


@fn("age", "age(date_of_birth[, ref_date]) - completed years at ref date (default submission date)")
async def _age(ctx: EvalContext, a: list[V]) -> V:
    if a[0].unknown:
        return a[0]
    d = parse_date(a[0].value)
    ref = parse_date(a[1].value) if len(a) > 1 else ctx.submission_date
    if not d or not ref:
        return V.unk("not_a_date", a[0].evidence)
    return V(years_between(d, ref), a[0].conf, False, a[0].evidence)


@fn("days_between", "days_between(a, b) - b minus a in days")
async def _days_between(ctx: EvalContext, a: list[V]) -> V:
    conf, ev = merge(*a)
    if any(x.unknown for x in a):
        return V(None, conf, True, ev, reason_of(*a))
    d1, d2 = parse_date(a[0].value), parse_date(a[1].value)
    if not d1 or not d2:
        return V(None, conf, True, ev, "not_a_date")
    return V((d2 - d1).days, conf, False, ev)


@fn("months_between", "months_between(a, b) - b minus a in months (fractional)")
async def _months_between(ctx: EvalContext, a: list[V]) -> V:
    conf, ev = merge(*a)
    if any(x.unknown for x in a):
        return V(None, conf, True, ev, reason_of(*a))
    d1, d2 = parse_date(a[0].value), parse_date(a[1].value)
    if not d1 or not d2:
        return V(None, conf, True, ev, "not_a_date")
    return V(round(months_between(d1, d2), 2), conf, False, ev)


@fn("days_until", "days_until(date) - days from the submission date to date")
async def _days_until(ctx: EvalContext, a: list[V]) -> V:
    return await _days_between(ctx, [V(ctx.submission_date), a[0]])


@fn("days_since", "days_since(date) - days from date to the submission date")
async def _days_since(ctx: EvalContext, a: list[V]) -> V:
    return await _days_between(ctx, [a[0], V(ctx.submission_date)])


@fn("covers", "covers(start, end, from, to) - [start, end] covers the whole period [from, to]")
async def _covers(ctx: EvalContext, a: list[V]) -> V:
    conf, ev = merge(*a)
    if any(x.unknown for x in a):
        return V(None, conf, True, ev, reason_of(*a))
    s, e, f, t = (parse_date(x.value) for x in a)
    if not all((s, e, f, t)):
        return V(None, conf, True, ev, "not_a_date")
    return V(s <= f and e >= t, conf, False, ev)


@fn("date", "date(x) - parse a date")
async def _date(ctx: EvalContext, a: list[V]) -> V:
    if a[0].unknown:
        return a[0]
    d = parse_date(a[0].value)
    return V(d, a[0].conf, d is None, a[0].evidence, None if d else "not_a_date")


@fn("number", "number(x) - parse a number")
async def _number(ctx: EvalContext, a: list[V]) -> V:
    if a[0].unknown:
        return a[0]
    n = parse_number(a[0].value)
    return V(n, a[0].conf, n is None, a[0].evidence, None if n is not None else "not_numeric")


@fn("lower", "lower(x)")
async def _lower(ctx: EvalContext, a: list[V]) -> V:
    return a[0] if a[0].unknown else V(str(a[0].value).lower(), a[0].conf, False, a[0].evidence)


@fn("len", "len(x) - length of a string or list")
async def _len(ctx: EvalContext, a: list[V]) -> V:
    return a[0] if a[0].unknown else V(len(a[0].value or []), a[0].conf, False, a[0].evidence)


@fn("abs", "abs(x)")
async def _abs(ctx: EvalContext, a: list[V]) -> V:
    n = parse_number(a[0].value)
    return V(abs(n) if n is not None else None, a[0].conf, a[0].unknown or n is None, a[0].evidence)


@fn("min", "min(a, b, ...) or min(list)")
async def _min(ctx: EvalContext, a: list[V]) -> V:
    conf, ev = merge(*a)
    vals = a[0].value if len(a) == 1 and isinstance(a[0].value, list) else [x.value for x in a]
    nums = [parse_number(x) for x in vals if parse_number(x) is not None]
    return V(min(nums) if nums else None, conf, not nums or any(x.unknown for x in a), ev)


@fn("max", "max(a, b, ...) or max(list)")
async def _max(ctx: EvalContext, a: list[V]) -> V:
    conf, ev = merge(*a)
    vals = a[0].value if len(a) == 1 and isinstance(a[0].value, list) else [x.value for x in a]
    nums = [parse_number(x) for x in vals if parse_number(x) is not None]
    return V(max(nums) if nums else None, conf, not nums or any(x.unknown for x in a), ev)


@fn("sum", "sum(list)")
async def _sum(ctx: EvalContext, a: list[V]) -> V:
    vals = a[0].value if isinstance(a[0].value, list) else [a[0].value]
    nums = [parse_number(x) for x in vals]
    if any(n is None for n in nums):
        return V.unk("not_numeric", a[0].evidence)
    return V(sum(nums), a[0].conf, False, a[0].evidence)


@fn("coalesce", "coalesce(a, b, ...) - first known, non-empty value", lazy=True)
async def _coalesce(ctx: EvalContext, nodes: list) -> V:
    last = V.unk("all_missing")
    for n in nodes:
        v = await evaluate(n, ctx)
        if not v.unknown and v.value not in (None, ""):
            return v
        last = v
    return last


@fn("if", "if(cond, a, b) - conditional value", lazy=True)
async def _if(ctx: EvalContext, nodes: list) -> V:
    c = await evaluate(nodes[0], ctx)
    if c.unknown:
        return c
    return await evaluate(nodes[1] if truthy(c.value) else nodes[2], ctx)


@fn("param", "param('P19') or param('BP02_MAX_AREA_M2') - configurable parameter value")
async def _param(ctx: EvalContext, a: list[V]) -> V:
    k = str(a[0].value)
    if k in ctx.params:
        return V(ctx.params[k])
    return V.unk(f"unknown_parameter:{k}")


@fn("any_true", "any_true(list) - any element truthy")
async def _any_true(ctx: EvalContext, a: list[V]) -> V:
    vals = a[0].value if isinstance(a[0].value, list) else [a[0].value]
    return V(any(truthy(x) for x in vals), a[0].conf, a[0].unknown, a[0].evidence)


@fn("all_true", "all_true(list) - every element truthy")
async def _all_true(ctx: EvalContext, a: list[V]) -> V:
    vals = a[0].value if isinstance(a[0].value, list) else [a[0].value]
    return V(bool(vals) and all(truthy(x) for x in vals), a[0].conf, a[0].unknown, a[0].evidence)


def describe(value: Any) -> str:
    if isinstance(value, DocView):
        return f"<doc {value.role}: {len(value.files)} file(s)>"
    if isinstance(value, DocFile):
        return f"<file {value.role}/{value.attachment_id}>"
    return repr(value)
