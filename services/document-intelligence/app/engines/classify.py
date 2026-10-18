"""C2 document classification against the SDF document-type library (FR-005, FR-006).

Hybrid ensemble:
  1. lexical evidence - title phrase, Arabic name, keywords, field labels, issuer names;
  2. semantic similarity - pgvector RAG over document-type descriptions + exemplars;
  3. vision-language model - page image + OCR text, constrained to the candidate list.
The ensemble returns the top type, a calibrated confidence and the ranked alternatives."""
from __future__ import annotations

import math
import re

from idp_common.textmatch import normalise

GENERIC = {"certificate", "letter", "report", "document", "copy", "request", "permit", "approval", "uaq", "umm", "quwain",
           "contract", "form", "card", "licence", "license", "plan", "noc"}


def field_label(name: str) -> str:
    return re.sub(r"_", " ", name).replace(" no", " number").replace(" m2", "").strip()


def lexical_scores(text: str, candidates: list[dict]) -> list[dict]:
    t_norm = normalise(text)
    head = normalise(text[: max(400, len(text) // 4)])
    raw_ar = text
    out = []
    for dt in candidates:
        name = dt.get("name_en", "")
        base_name = re.sub(r"\([^)]*\)", "", name).strip()
        titles = [base_name] + [a for a in dt.get("aliases", []) if a != base_name]
        score, ev = 0.0, []
        in_head = [t for t in titles if len(normalise(t)) > 4 and _phrase_in(normalise(t), head)]
        in_body = [t for t in titles if len(normalise(t)) > 4 and _phrase_in(normalise(t), t_norm)]
        if in_head:
            best = max(in_head, key=len)
            score += 4.0 + min(len(normalise(best).split()), 4) * 0.25
            ev.append(f"title '{best}'")
        elif in_body:
            score += 1.8
            ev.append(f"name '{max(in_body, key=len)}' in body")
        for alt in re.findall(r"\(([^)]+)\)", name):
            if alt.lower() in (dt.get("accepted_issuers") or "").lower():
                continue  # issuer name in parentheses is evidence of the issuer, not of the type
            if len(alt) > 3 and _phrase_in(normalise(alt), t_norm):
                score += 1.0
                ev.append(f"alias '{alt}'")
        ar = dt.get("name_ar", "")
        if ar and ar in raw_ar:
            score += 2.0
            ev.append("Arabic name")
        kws = [k for k in dt.get("keywords", []) if k.lower() not in GENERIC]
        hits = [k for k in kws if (normalise(k) and normalise(k) in t_norm) or (k in raw_ar)]
        score += 0.6 * min(len(hits), 5)
        labels = [field_label(f["name"]) for f in dt.get("fields", [])]
        lh = [l for l in labels if len(l) > 3 and normalise(l) in t_norm]
        score += 0.35 * min(len(lh), 10)
        if lh:
            ev.append(f"{len(lh)} field labels")
        out.append({"doc_type_id": dt["doc_type_id"], "score": round(score, 3), "evidence": ev})
    return sorted(out, key=lambda x: -x["score"])


def _phrase_in(phrase: str, text: str) -> bool:
    """Whole-word phrase containment ('site plan' must not match inside 'website planner')."""
    return bool(phrase) and re.search(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", text) is not None


def calibrate(top: float, second: float) -> float:
    """Map the score gap and the absolute evidence to a confidence in [0, 0.99].

    Calibrated on the synthetic set: a printed title plus field labels gives >= 0.9; labels
    alone (no title) stay below the 0.85 threshold unless the gap to the runner-up is large."""
    if top <= 0:
        return 0.0
    margin = math.tanh(max(top - second, 0) / 2.2)
    support = min(1.0, top / 4.5)
    return round(min(0.99, (0.5 + 0.5 * margin) * support), 3)


def cosine(a: list[float], b: list[float]) -> float:
    num = sum(x * y for x, y in zip(a, b))
    da = math.sqrt(sum(x * x for x in a)) or 1.0
    db = math.sqrt(sum(y * y for y in b)) or 1.0
    return num / (da * db)


def ensemble(lex: list[dict], semantic: dict[str, float] | None, vlm: dict | None, expected: str | None) -> dict:
    scores = {x["doc_type_id"]: x["score"] for x in lex}
    if semantic:
        for k, s in semantic.items():
            scores[k] = scores.get(k, 0.0) + 1.5 * max(s, 0.0)
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    if not ranked:
        return {"doc_type_id": None, "confidence": 0.0, "method": "none", "alternatives": []}
    top_id, top = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    conf = calibrate(top, second)
    method = "lexical+semantic" if semantic else "lexical"
    if vlm and vlm.get("doc_type_id") in scores:
        vc = float(vlm.get("confidence") or 0)
        if vlm["doc_type_id"] == top_id:
            conf = round(min(0.99, max(conf, vc) + 0.05), 3)
            method += "+vlm(agree)"
        elif vc >= conf + 0.1:
            top_id, conf = vlm["doc_type_id"], round(vc * 0.9, 3)
            method += "+vlm(override)"
        else:
            conf = round(conf * 0.85, 3)
            method += "+vlm(disagree)"
    alts = [{"doc_type_id": k, "score": round(v, 3)} for k, v in ranked[1:4]]
    return {"doc_type_id": top_id, "confidence": conf, "method": method, "alternatives": alts,
            "matches_expected": (top_id == expected) if expected else None,
            "evidence": next((x["evidence"] for x in lex if x["doc_type_id"] == top_id), [])}
