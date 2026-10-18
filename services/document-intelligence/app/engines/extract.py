"""C3 field extraction (FR-007): value, confidence, page and bounding box for every field of
the document type. The VLM is the primary extractor; a label-aware key-value extractor over
the OCR / text layer is used for agreement checking and as the fallback. Deterministic
validators (Emirates ID Luhn, MRZ, IBAN, dates) adjust confidence."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from idp_common.textmatch import normalise
from idp_common.validators import eid_valid, iban_valid, parse_date, parse_number

LIST_FIELDS = {"activities", "members", "items", "employees", "heirs", "hs_codes", "container_nos", "cas_numbers",
               "sections_present", "sheets_present", "licence_classes", "included_workers", "parameters", "employment",
               "boundary_points", "persons", "parties", "commitments", "areas", "managers", "drawing_nos", "hazard_classes",
               "activity_types", "ingredients", "documents_ticked", "conditions"}
BOOL_SUFFIX = ("_present", "_confirmed", "signed_by_both", "signed_by_all", "no_objection_statement", "layout_present", "map_present")
NUM_HINTS = ("_m2", "area_m2", "total_area", "capacity", "_count", "amount", "_pct", "value", "weight", "_kg", "gallons", "sum_", "fees",
             "rent", "capital", "total_", "length_m", "distance", "number_of", "guards", "floors", "level_value", "gate_level",
             "compaction", "bearing", "warranty_years", "duration_years", "no_of_cheques", "capacity_persons", "employee_count",
             "days_outside", "completion_pct", "parking_count", "building_height")
SYNONYMS = {
    "id_number": ["id number", "emirates id", "identity number", "id no", "رقم الهوية"],
    "name_en": ["name", "full name", "name english", "name (english)"],
    "name_ar": ["الاسم", "name arabic", "name (arabic)", "arabic name"],
    "expiry_date": ["expiry date", "date of expiry", "valid until", "expires", "expiry", "تاريخ الانتهاء", "valid to"],
    "issue_date": ["issue date", "date of issue", "issued on", "issued", "تاريخ الإصدار", "تاريخ الاصدار"],
    "date_of_birth": ["date of birth", "dob", "birth date", "تاريخ الميلاد"],
    "nationality": ["nationality", "الجنسية"],
    "plate_no": ["plate no", "plate number", "plate", "رقم اللوحة"],
    "vehicle_type": ["vehicle type", "type of vehicle", "نوع المركبة"],
    "owner_name": ["owner name", "owner", "registered owner", "اسم المالك", "المالك"],
    "license_no": ["license no", "licence no", "license number", "licence number", "trade license no", "رقم الرخصة"],
    "trade_name_en": ["trade name", "trade name (english)", "trade name english"],
    "trade_name_ar": ["الاسم التجاري", "trade name (arabic)", "trade name arabic"],
    "legal_type": ["legal type", "legal form", "الشكل القانوني"],
    "activities": ["activities", "activity", "business activities", "الأنشطة", "النشاط"],
    "members": ["members", "owners", "partners", "owner/partners", "الأعضاء", "الشركاء"],
    "issuing_authority": ["issuing authority", "issued by", "authority", "جهة الإصدار"],
    "parcel_id": ["parcel id", "pid", "parcel", "رقم القطعة الموحد"],
    "plot_no": ["plot no", "plot number", "plot", "رقم القطعة"],
    "land_use": ["land use", "usage", "استخدام الأرض"],
    "decision": ["decision", "status", "result", "القرار"],
    "permit_no": ["permit no", "permit number", "رقم التصريح"],
    "passport_no": ["passport no", "passport number", "document no", "رقم الجواز"],
}

DATE_RX = re.compile(r"(\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}|\d{1,2} [A-Za-z]{3,9} \d{4})")
EID_RX = re.compile(r"\b784-?\d{4}-?\d{7}-?\d\b")
IBAN_RX = re.compile(r"\bAE\d{2}\s?(?:\d{4}\s?){4}\d{3}\b")


def field_type(name: str, declared: str | None = None) -> str:
    if declared and declared not in ("text", ""):
        return declared
    if name in LIST_FIELDS:
        return "list"
    if name.endswith(BOOL_SUFFIX) or name in BOOL_SUFFIX:
        return "boolean"
    if "date" in name or name.endswith("_datetime"):
        return "date"
    if any(h in name for h in NUM_HINTS):
        return "number"
    return "text"


def label_candidates(name: str) -> list[str]:
    base = name.replace("_", " ")
    c = {base, base.replace(" no", " number"), base.replace(" no", " no."), base.replace(" en", "").replace(" ar", ""),
         base.replace(" m2", " (m2)"), base.replace(" m2", " m²"), base.replace(" m2", "")}
    c.update(SYNONYMS.get(name, []))
    return [x.strip() for x in c if x.strip()]


def _norm_label(s: str) -> str:
    return re.sub(r"[^a-z0-9؀-ۿ ]", " ", s.lower()).strip()


KV_RX = re.compile(r"^\s*([^:：]{2,60}?)\s*[:：]\s*(.+?)\s*$")


def kv_lines(text: str) -> list[tuple[str, str, int]]:
    out = []
    for i, line in enumerate(text.splitlines()):
        m = KV_RX.match(line)
        if m:
            out.append((m.group(1), m.group(2), i))
    return out


def coerce(value: str, typ: str):
    v = value.strip().strip("|").strip()
    if typ == "date":
        d = parse_date(v)
        return d.isoformat() if d else None
    if typ == "number":
        return parse_number(v)
    if typ == "list":
        parts = [p.strip() for p in re.split(r"[;،؛|]|,(?!\d)", v) if p.strip()]
        return parts or None
    if typ == "boolean":
        lv = v.lower()
        if lv in ("yes", "y", "true", "confirmed", "present", "نعم", "✓"):
            return True
        if lv in ("no", "n", "false", "not confirmed", "absent", "لا"):
            return False
        return None
    if re.fullmatch(r"no[ _]objection", v.strip(), re.I):
        return "no_objection"
    return v


def heuristic_extract(text: str, fields: list[dict]) -> dict:
    kvs = kv_lines(text)
    out: dict = {}
    norm_kvs = [(_norm_label(k), v, ln) for k, v, ln in kvs]
    for f in fields:
        name = f["name"]
        typ = field_type(name, f.get("type"))
        best, best_score = None, 0.0
        for cand in label_candidates(name):
            nc = _norm_label(cand)
            for k, v, ln in norm_kvs:
                if not k:
                    continue
                if k == nc:
                    sc = 1.0
                else:
                    sc = SequenceMatcher(None, k, nc).ratio()
                    # 'Vehicle Plate No' ~ 'plate no' - only for multi-word candidates, so 'date' never matches 'start date'
                    if len(nc.split()) >= 2 and (k.endswith(" " + nc) or k.startswith(nc + " ")):
                        sc = max(sc, 0.9)
                if sc > best_score:
                    best, best_score = (v, ln), sc
        if best and best_score >= 0.86:
            val = coerce(best[0], typ)
            if val is not None and val != "":
                out[name] = {"value": val, "confidence": 0.95 if best_score >= 0.99 else 0.88, "line": best[1],
                             "raw": best[0], "method": "label"}
                continue
        # typed fallbacks
        if name in ("id_number", "owner_id", "neighbor_id_number", "principal_id") and EID_RX.search(text):
            out[name] = {"value": EID_RX.search(text).group(0), "confidence": 0.8, "method": "pattern"}
        elif name == "iban" and IBAN_RX.search(text):
            out[name] = {"value": IBAN_RX.search(text).group(0).replace(" ", ""), "confidence": 0.8, "method": "pattern"}
        elif name == "mrz":
            m = re.search(r"(P<[A-Z<]{5,}[\s\n]+[A-Z0-9<]{44})", text)
            if m:
                out[name] = {"value": m.group(1).replace(" ", ""), "confidence": 0.85, "method": "pattern"}
    return out


def validate_value(name: str, value) -> tuple[float, str | None]:
    """Confidence multiplier and validation note for a field value."""
    if value is None:
        return 0.0, "empty"
    if name in ("id_number",) and isinstance(value, str) and value.startswith("784"):
        return (1.0, "eid luhn ok") if eid_valid(value) else (0.5, "eid check digit invalid")
    if name == "iban":
        return (1.0, "iban ok") if iban_valid(str(value)) else (0.5, "iban invalid")
    if "date" in name and isinstance(value, str) and not parse_date(value):
        return 0.6, "not a valid date"
    return 1.0, None


def locate(value, pages) -> tuple[int | None, list[float] | None]:
    """Find the page and bounding box of a value among the page words."""
    if value is None:
        return None, None
    s = value if isinstance(value, str) else (", ".join(map(str, value)) if isinstance(value, list) else str(value))
    if isinstance(value, float) and value.is_integer():
        s = str(int(value))
    toks = [t for t in re.split(r"\s+", s.strip()) if t][:6]
    if not toks:
        return None, None
    nt = [normalise(t) or t.lower() for t in toks]
    for p in pages:
        words = p.words
        nw = [normalise(w.text) or w.text.lower() for w in words]
        for i in range(len(words)):
            if nw[i] != nt[0] and not (len(nt[0]) > 3 and nt[0] in nw[i]):
                continue
            j, k = i, 0
            boxes = []
            while j < len(words) and k < len(nt) and (nw[j] == nt[k] or (len(nt[k]) > 3 and nt[k] in nw[j]) or nw[j] in nt[k]):
                boxes.append(words[j].bbox)
                j += 1
                k += 1
            if boxes and k >= max(1, len(nt) // 2):
                return p.number, [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]
    return None, None


def merge_extractions(fields: list[dict], heur: dict, vlm: dict | None, pages, page_conf: float) -> dict:
    out = {}
    for f in fields:
        name = f["name"]
        if name in ("image", "view") and pages:
            # image-type documents (logos, photos): the "field" is the image itself
            out[name] = {"value": "image" if name == "image" else "unspecified", "confidence": 0.95, "page": 1, "bbox": [0, 0, 1, 1],
                         "mandatory": f.get("mandatory", False), "method": "image", "validation": None}
            continue
        h = heur.get(name)
        v = (vlm or {}).get(name) if vlm else None
        typ = field_type(name, f.get("type"))
        chosen, method = None, None
        if v and v.get("value") not in (None, "", []):
            vv = coerce(str(v["value"]), typ) if not isinstance(v["value"], (list, bool, int, float)) else v["value"]
            vc = float(v.get("confidence") or 0.8)
            if h and _same(h["value"], vv):
                chosen, conf, method = vv, min(0.99, max(vc, h["confidence"]) + 0.04), "vlm+label(agree)"
            elif h:
                chosen, conf, method = (vv, vc * 0.85, "vlm(disagree)") if vc >= h["confidence"] else (h["value"], h["confidence"] * 0.85, "label(disagree)")
            else:
                chosen, conf, method = vv, vc, "vlm"
        elif h:
            chosen, conf, method = h["value"], h["confidence"], h.get("method", "label")
        if chosen is None:
            out[name] = {"value": None, "confidence": 0.0, "mandatory": f.get("mandatory", False), "method": None}
            continue
        mult, note = validate_value(name, chosen)
        conf = conf * mult * (page_conf if page_conf else 1.0)
        page, bbox = locate(chosen, pages)
        out[name] = {"value": chosen, "confidence": round(conf, 3), "page": page, "bbox": bbox,
                     "mandatory": f.get("mandatory", False), "method": method, "validation": note}
    return out


def _same(a, b) -> bool:
    if isinstance(a, list) or isinstance(b, list):
        sa = {normalise(str(x)) for x in (a if isinstance(a, list) else [a])}
        sb = {normalise(str(x)) for x in (b if isinstance(b, list) else [b])}
        return bool(sa & sb)
    na, nb = parse_number(a) if not isinstance(a, str) or re.fullmatch(r"[\d.,\s]+", str(a)) else None, None
    if na is not None:
        nb = parse_number(b)
        return nb is not None and abs(na - nb) < 1e-6
    return normalise(str(a)) == normalise(str(b))
