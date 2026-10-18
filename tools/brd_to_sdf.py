#!/usr/bin/env python3
"""Generate the machine-readable Service Definition File (SDF) seed from the BRD.

The BRD (Sections 10-13) is the normative source of service definitions. This tool
converts the .docx (via pandoc -> HTML) into JSON seed files consumed by the
sdf-registry service:

    sdf/seed/doc_types.json      115 canonical document types (11.2, 11.3, 11.4)
    sdf/seed/services.json       service definitions (11.1 + 12.x)
    sdf/seed/parameters.json     P01..P38 (10.9)
    sdf/seed/lists.json          L01..L27 (10.10)
    sdf/seed/global_rules.json   G01..G31 (10.11)
    sdf/seed/error_codes.json    error catalogue + bilingual messages (13.1, 13.2)

Usage:
    python tools/brd_to_sdf.py "path/to/BRD.docx" [--out sdf/seed]
    python tools/brd_to_sdf.py brd.html            (pre-converted HTML)

Hand-authored rule expressions live in sdf/expressions/*.yaml and are merged by the
registry seeder, so re-running this tool never loses curated DSL.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path


# --------------------------------------------------------------------------- HTML -> blocks
class _BlockParser(HTMLParser):
    """Flattens pandoc HTML into a sequence of heading / paragraph / table blocks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[dict] = []
        self._text: list[str] | None = None
        self._heading: int | None = None
        self._table_stack: list[list[list[str]]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._cell_paras: list[str] | None = None
        self._in_p_cell = False

    # helpers
    def _flush_text(self) -> str:
        t = "".join(self._text or [])
        self._text = None
        return re.sub(r"\s+", " ", t).strip()

    def handle_starttag(self, tag, attrs):
        if tag in ("h1", "h2", "h3", "h4", "h5") and not self._table_stack:
            self._heading = int(tag[1])
            self._text = []
        elif tag == "p" and not self._table_stack:
            self._text = []
        elif tag == "table":
            self._table_stack.append([])
        elif tag == "tr" and self._table_stack:
            self._row = []
        elif tag in ("td", "th") and self._table_stack:
            self._cell_paras = []
            self._text = []
        elif tag == "p" and self._table_stack and self._cell_paras is not None:
            # paragraph inside a cell: close the current buffer as a paragraph
            t = self._flush_text()
            if t:
                self._cell_paras.append(t)
            self._text = []
        elif tag == "li" and self._table_stack and self._cell_paras is not None:
            t = self._flush_text()
            if t:
                self._cell_paras.append(t)
            self._text = []
        elif tag == "br" and self._text is not None:
            self._text.append("\n")

    def handle_endtag(self, tag):
        if tag in ("h1", "h2", "h3", "h4", "h5") and self._heading and not self._table_stack:
            self.blocks.append({"t": "h", "level": self._heading, "text": self._flush_text()})
            self._heading = None
        elif tag == "p" and not self._table_stack and self._text is not None:
            t = self._flush_text()
            if t:
                self.blocks.append({"t": "p", "text": t})
        elif tag in ("p", "li") and self._table_stack and self._cell_paras is not None:
            t = self._flush_text()
            if t:
                self._cell_paras.append(t)
            self._text = []
        elif tag in ("td", "th") and self._table_stack and self._cell_paras is not None:
            t = self._flush_text()
            if t:
                self._cell_paras.append(t)
            if self._row is not None:
                self._row.append("\n".join(self._cell_paras))
            self._cell_paras = None
            self._text = None
        elif tag == "tr" and self._table_stack and self._row is not None:
            self._table_stack[-1].append(self._row)
            self._row = None
        elif tag == "table" and self._table_stack:
            rows = self._table_stack.pop()
            if not self._table_stack:
                self.blocks.append({"t": "table", "rows": rows})

    def handle_data(self, data):
        if self._text is not None:
            self._text.append(data)


def load_blocks(src: Path) -> list[dict]:
    if src.suffix.lower() == ".docx":
        out = subprocess.run(["pandoc", str(src), "-t", "html"], check=True, capture_output=True, text=True)
        text = out.stdout
    else:
        text = src.read_text(encoding="utf-8")
    p = _BlockParser()
    p.feed(text)
    return p.blocks


# --------------------------------------------------------------------------- helpers
def clean(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(s or "")).strip()


def split_en_ar(cell: str) -> tuple[str, str]:
    parts = [clean(x) for x in cell.split("\n") if clean(x)]
    en = [p for p in parts if not re.search(r"[؀-ۿ]", p)]
    ar = [p for p in parts if re.search(r"[؀-ۿ]", p)]
    return (" ".join(en), " ".join(ar))


def section_slice(blocks: list[dict], start_pat: str, end_level: int | None = None) -> list[dict]:
    """Blocks after the heading matching start_pat up to the next heading of <= level."""
    rx = re.compile(start_pat)
    for i, b in enumerate(blocks):
        if b["t"] == "h" and rx.search(b["text"]):
            lvl = b["level"] if end_level is None else end_level
            out = []
            for nb in blocks[i + 1 :]:
                if nb["t"] == "h" and nb["level"] <= lvl:
                    break
                out.append(nb)
            return out
    raise ValueError(f"section not found: {start_pat}")


def first_table(blocks: list[dict]) -> list[list[str]]:
    for b in blocks:
        if b["t"] == "table":
            return b["rows"]
    return []


def is_header_row(row: list[str], first: str) -> bool:
    return bool(row) and clean(row[0]).upper().startswith(first)


def split_fields(s: str) -> list[str]:
    """'parcel_id (PID), plot_no, sector_no / sector_name' -> ['parcel_id','plot_no','sector_no','sector_name']"""
    s = clean(s)
    if s in ("", "-", "—"):
        return []
    s = re.sub(r"\([^)]*\)", "", s)
    out: list[str] = []
    for part in re.split(r"[,;]", s):
        for p in part.split("/"):
            p = clean(p)
            if not p or p == "-":
                continue
            p = p.split(" ")[0]
            p = re.sub(r"[^A-Za-z0-9_]", "", p)
            if p and re.match(r"^[a-z][a-z0-9_]*$", p) and p not in out:
                out.append(p)
    return out


PARAM_REF = re.compile(r"\bP(\d{2})\b")


# --------------------------------------------------------------------------- library
def parse_doc_types(blocks: list[dict]) -> list[dict]:
    lib = section_slice(blocks, r"^11\.2 Document Type Library")
    rows = first_table(lib)
    types: dict[str, dict] = {}
    for r in rows:
        if len(r) < 8 or not clean(r[0]).startswith("DT-"):
            continue
        en, ar = split_en_ar(r[1])
        max_age = clean(r[4])
        m = PARAM_REF.search(max_age)
        types[clean(r[0])] = {
            "doc_type_id": clean(r[0]),
            "name_en": en,
            "name_ar": ar,
            "accepted_issuers": clean(r[2]),
            "exp": clean(r[3]) == "Y",
            "max_age_param": f"P{m.group(1)}" if m else None,
            "qr": clean(r[5]) or "N",
            "stamp": clean(r[6]) or "N",
            "sign": clean(r[7]) or "N",
        }
    fields = section_slice(blocks, r"^11\.3 Extraction Fields")
    for r in first_table(fields):
        if len(r) < 3 or not clean(r[0]).startswith("DT-"):
            continue
        dt = types.get(clean(r[0]))
        if not dt:
            continue
        mand = split_fields(r[1])
        opt = split_fields(r[2])
        dt["fields"] = [{"name": f, "mandatory": True} for f in mand] + [
            {"name": f, "mandatory": False} for f in opt if f not in mand
        ]
        dt["extraction_notes"] = clean(r[3]) if len(r) > 3 else ""
    meta = section_slice(blocks, r"^11\.4 Document Type Metadata")
    for r in first_table(meta):
        if len(r) < 6 or not clean(r[0]).startswith("DT-"):
            continue
        dt = types.get(clean(r[0]))
        if not dt:
            continue
        parts = clean(r[5]).lower()
        dt["verify"] = clean(r[2])
        dt["e_document"] = clean(r[3]).lower().startswith("y")
        dt["validity_rule"] = clean(r[4])
        dt["parts"] = 0 if parts == "all" else int(parts) if parts.isdigit() else 1
        dt["metadata_source"] = clean(r[6]) if len(r) > 6 else ""
    for dt in types.values():
        dt.setdefault("fields", [])
        dt.setdefault("verify", "VISUAL")
        dt.setdefault("e_document", False)
        dt.setdefault("parts", 1)
        dt["category"] = categorise(dt)
    return list(types.values())


def categorise(dt: dict) -> str:
    i = dt["doc_type_id"]
    if i in ("DT-EID", "DT-PASSPORT", "DT-FAMILY-BOOK", "DT-DRIVING-LICENCE"):
        return "identity"
    if i.startswith(("DT-TL", "DT-DED", "DT-LEASE", "DT-MOA", "DT-CLASS")):
        return "licensing"
    if i.startswith("DT-NOC") or i in ("DT-EXT-NOC", "DT-CLEARANCE", "DT-MUN-CLEARANCE", "DT-SEC-CLEARANCE"):
        return "noc_approval"
    if "DWG" in i or i in ("DT-SITE-PLAN", "DT-SURVEY", "DT-SOIL", "DT-STR-CALC", "DT-SKETCH", "DT-ROUTE-PLAN"):
        return "technical"
    if "PHOTO" in i or i in ("DT-LOGO", "DT-AD-TEMPLATE"):
        return "image"
    if i.startswith(("DT-LAB", "DT-HALAL", "DT-MSDS", "DT-FOOD", "DT-INSPECTION")):
        return "laboratory_health"
    if i in ("DT-CUSTOMS-DEC", "DT-BOL", "DT-COO", "DT-INVOICE-PL"):
        return "shipment"
    if i.startswith("DT-VEH"):
        return "vehicle"
    return "letter_certificate"


def parse_parameters(blocks: list[dict]) -> list[dict]:
    rows = first_table(section_slice(blocks, r"^10\.9 Configurable Parameters"))
    out = []
    for r in rows:
        if len(r) < 4 or not re.match(r"^P\d{2}$", clean(r[0])):
            continue
        raw = clean(r[2])
        out.append(
            {
                "param_id": clean(r[0]),
                "name": clean(r[1]),
                "value": coerce_param(raw),
                "raw_default": raw,
                "description": clean(r[3]),
                "source": clean(r[4]) if len(r) > 4 else "",
            }
        )
    return out


def coerce_param(raw: str):
    if raw.lower() in ("true", "false"):
        return raw.lower() == "true"
    if re.match(r"^-?\d+$", raw):
        return int(raw)
    if re.match(r"^-?\d+\.\d+$", raw):
        return float(raw)
    if "," in raw:
        return [clean(x) for x in raw.split(",")]
    return raw


def parse_lists(blocks: list[dict]) -> list[dict]:
    rows = first_table(section_slice(blocks, r"^10\.10 Reference Lists"))
    out = []
    for r in rows:
        if len(r) < 3 or not re.match(r"^L\d{2}$", clean(r[0])):
            continue
        text = clean(r[2])
        en_part, _, ar_part = text.partition("|")
        values_en = [clean(v) for v in re.split(r"[;]", en_part) if clean(v)]
        values_ar = [clean(v) for v in re.split(r"[;؛,]", ar_part) if clean(v)]
        open_ended = any(k in text.lower() for k in ("to be supplied", "to be confirmed", "maintained", "configuration", "full list"))
        out.append(
            {
                "list_id": clean(r[0]),
                "name": clean(r[1]),
                "values": values_en,
                "values_ar": values_ar,
                "description": text,
                "status": "pending_confirmation" if open_ended else "proposed",
            }
        )
    return out


def parse_global_rules(blocks: list[dict]) -> list[dict]:
    rows = first_table(section_slice(blocks, r"^10\.11 Global Rules"))
    out = []
    for r in rows:
        if len(r) < 5 or not re.match(r"^G\d{2}$", clean(r[0])):
            continue
        out.append(
            {
                "rule_id": clean(r[0]),
                "class": clean(r[1]),
                "condition": clean(r[2]),
                "on_fail": clean(r[3]),
                "error_code": clean(r[4]),
                "business_rule": clean(r[5]) if len(r) > 5 else "",
                "implementation": "builtin",
                "active": True,
            }
        )
    return out


def parse_errors(blocks: list[dict]) -> list[dict]:
    codes: dict[str, dict] = {}
    for r in first_table(section_slice(blocks, r"^13\.1 Error Codes")):
        if len(r) < 4 or not clean(r[0]).startswith("E-"):
            continue
        codes[clean(r[0])] = {
            "error_code": clean(r[0]),
            "title": clean(r[1]),
            "default_outcome": clean(r[2]),
            "audience": clean(r[3]),
        }
    for r in first_table(section_slice(blocks, r"^13\.2 Applicant Messages")):
        if len(r) < 3 or not clean(r[0]).startswith("E-"):
            continue
        c = codes.setdefault(clean(r[0]), {"error_code": clean(r[0])})
        c["message_en"] = clean(r[1])
        c["message_ar"] = clean(r[2])
    return list(codes.values())


def parse_service_list(blocks: list[dict]) -> dict[str, dict]:
    rows = first_table(section_slice(blocks, r"^11\.1 Service List"))
    out: dict[str, dict] = {}
    group = ""
    for r in rows:
        if len(r) == 1 or (len(r) > 1 and all(not clean(c) for c in r[1:])):
            group = clean(r[0]).title()
            continue
        if len(r) < 7 or clean(r[0]).upper() == "SERVICE ID":
            continue
        en, ar = split_en_ar(r[1])
        out[clean(r[0])] = {
            "service_id": clean(r[0]),
            "name_en": en,
            "name_ar": ar,
            "applicant_types": clean(r[2]),
            "documents_summary": clean(r[3]),
            "rules_count": clean(r[4]),
            "ai_level": clean(r[5]),
            "stp": clean(r[6]),
            "catalogue_group": group,
        }
    return out


# --------------------------------------------------------------------------- services
DEPARTMENTS = {
    "Tourism": "TAD",
    "Economy": "DED",
}

COND_APP_RX = re.compile(r"\(([^()]*app\.[^()]*)\)")


def parse_services(blocks: list[dict], service_list: dict[str, dict]) -> list[dict]:
    sec = section_slice(blocks, r"^12\. Service Definitions")
    services: list[dict] = []
    current: dict | None = None
    group = ""
    pending_label = ""
    for b in sec:
        if b["t"] == "h" and b["level"] == 2:
            group = re.sub(r"^12\.\d+\s+", "", b["text"])
            continue
        if b["t"] == "h" and b["level"] == 3:
            m = re.match(r"^12\.\d+\.\d+\s+(\S+)\s+[–-]\s+(.*)$", b["text"])
            if not m:
                continue
            current = new_service(m.group(1), m.group(2), group, service_list)
            services.append(current)
            continue
        if current is None:
            continue
        if b["t"] == "p":
            pending_label = b["text"].upper()
            continue
        if b["t"] != "table":
            continue
        rows = b["rows"]
        head = [clean(c).upper() for c in rows[0]] if rows else []
        if head and head[0].startswith("SERVICE ID"):
            parse_header_table(current, rows)
        elif "APPLICATION DATA" in pending_label or (head[:3] == ["#", "FIELD", "KEY"]):
            current["application_data"] = parse_app_data(rows)
        elif "REQUIRED DOCUMENTS" in pending_label or (len(head) > 3 and "ROLE / DOC TYPE" in head[3]):
            current["documents"] = parse_documents(rows)
        elif "DOCUMENT METADATA" in pending_label or (head and head[0].startswith("ROLE / DOC TYPE")):
            apply_fields_used(current, rows)
        elif "PROCESSING RULES" in pending_label or (head and head[0] == "RULE ID"):
            current["rules"] = parse_rules(current, rows)
        elif "OUTCOME SUMMARY" in pending_label or (head and head[0] == "OUTCOME"):
            current["outcome_summary"] = {clean(r[0]): clean(r[1]) for r in rows[1:] if len(r) >= 2}
        pending_label = ""
    for s in services:
        finalise_service(s)
    return services


def new_service(sid: str, name: str, group: str, service_list: dict[str, dict]) -> dict:
    listed = service_list.get(sid, {})
    dept = "Municipality"
    for k, v in DEPARTMENTS.items():
        if group.startswith(k):
            dept = v
    return {
        "service_id": sid,
        "source_code": sid,
        "name_en": listed.get("name_en") or clean(name),
        "name_ar": listed.get("name_ar", ""),
        "department": dept,
        "group": group,
        "applicant_types": listed.get("applicant_types", ""),
        "purpose": "",
        "srs_reference": "",
        "allowed_formats": [],
        "ai_level": listed.get("ai_level", "Not listed"),
        "stp_eligible": listed.get("stp", "No"),
        "auto_reject_enabled": False,
        "post_verification_step": "",
        "review_route": [],
        "requires_fines_clearance": False,
        "application_data": [],
        "documents": [],
        "rules": [],
        "error_codes": [],
        "outcome_summary": {},
        "status": "approved",
    }


FORMAT_MAP = {"PDF": "PDF", "JPG": "JPG", "JPEG": "JPEG", "PNG": "PNG", "DOC": "DOC", "DOCX": "DOCX", "DWG": "DWG", "WORD": "DOCX"}


def parse_header_table(s: dict, rows: list[list[str]]) -> None:
    for r in rows:
        if len(r) < 2:
            continue
        k, v = clean(r[0]).upper(), clean(r[1])
        if k.startswith("SERVICE ID"):
            parts = [clean(x) for x in v.split("/")]
            s["source_code"] = parts[-1] if len(parts) > 1 else parts[0]
        elif k == "GROUP":
            s["group"] = v
        elif k == "APPLICANT":
            s["applicant_types"] = v
        elif k == "PURPOSE":
            s["purpose"] = v
        elif k == "SRS REFERENCE":
            s["srs_reference"] = v
        elif k.startswith("ALLOWED ATTACHMENT FORMATS"):
            head = v.split("(")[0]
            fmts = []
            for tok in re.split(r"[,/ ]+", head.upper()):
                if tok in FORMAT_MAP and FORMAT_MAP[tok] not in fmts:
                    fmts.append(FORMAT_MAP[tok])
            if "JPG" in fmts and "JPEG" not in fmts:
                fmts.append("JPEG")
            s["allowed_formats"] = fmts
            s["allowed_formats_note"] = v
        elif k.startswith("SERVICE NAME (AR)"):
            s["name_ar"] = s["name_ar"] or v
        elif k.startswith("AI LEVEL"):
            s["ai_level"] = v.split(" ")[0] if v else s["ai_level"]
            if v.lower().startswith("not listed"):
                s["ai_level"] = "Not listed"
        elif k.startswith("STP ELIGIBLE"):
            s["stp_eligible"] = v.split(" ")[0].strip(" -") or "No"
            s["stp_note"] = v
        elif k.startswith("AFTER APPROVE"):
            s["post_verification_step"] = v
        elif k.startswith("REVIEW ROUTE"):
            s["review_route"] = [clean(x) for x in re.split(r"->|→", v) if clean(x)]
        elif k.startswith("FINES CLEARANCE"):
            s["requires_fines_clearance"] = v.lower().startswith("required")
        elif k.startswith("AUTO REJECT"):
            s["auto_reject_enabled"] = v.lower().startswith(("yes", "true"))
        elif k.startswith("SERVICE ERROR CODES"):
            s["error_codes"] = re.findall(r"E-C\d-\d{3}", v)


TYPE_MAP = [
    ("alphanumeric", "text"),
    ("alpha numeric", "text"),
    ("date", "date"),
    ("number", "number"),
    ("numeric", "number"),
    ("list", "list"),
    ("drop", "list"),
    ("bool", "boolean"),
    ("y/n", "boolean"),
    ("identifier", "identifier"),
    ("text", "text"),
]


def parse_app_data(rows: list[list[str]]) -> list[dict]:
    out = []
    for r in rows[1:]:
        if len(r) < 5:
            continue
        keys = [clean(k) for k in clean(r[2]).split(",") if clean(k)]
        labels = [clean(x) for x in clean(r[1]).split("/")]
        raw_type = clean(r[3]).lower()
        typ = next((t for k, t in TYPE_MAP if k in raw_type), "text")
        note = clean(r[6]) if len(r) > 6 else ""
        if note.upper() in ("Y/N", "YES/NO"):
            typ = "boolean"
        for i, key in enumerate(keys):
            key = re.sub(r"[^a-z0-9_]", "", key.lower())
            if not key:
                continue
            out.append(
                {
                    "key": key,
                    "label_en": labels[i] if i < len(labels) else labels[0],
                    "type": typ,
                    "raw_type": clean(r[3]),
                    "mandatory": clean(r[4]).upper().startswith("M"),
                    "basis": clean(r[5]) if len(r) > 5 else "",
                    "note": note,
                    "options": parse_options(note) if typ == "list" else [],
                }
            )
    return out


def parse_options(note: str) -> list[str]:
    if "/" in note and len(note) < 120 and ":" not in note:
        return [clean(x) for x in note.split("/") if clean(x)]
    m = re.search(r"\(([^)]+)\)", note)
    if m and "/" in m.group(1):
        return [clean(x) for x in m.group(1).split("/") if clean(x)]
    return []


def parse_documents(rows: list[list[str]]) -> list[dict]:
    docs = []
    for r in rows[1:]:
        if len(r) < 5 or not clean(r[0]).isdigit():
            continue
        role_cell = [clean(x) for x in r[3].split("\n") if clean(x)]
        role = role_cell[0] if role_cell else ""
        doc_type = next((x for x in role_cell if x.startswith("DT-")), "")
        if role.startswith("DT-") and len(role_cell) == 1:
            role, doc_type = role.replace("DT-", "").replace("-", "_"), role
        req = clean(r[4]).upper()[:1] or "M"
        cond = clean(r[6]) if len(r) > 6 else ""
        doc = {
            "seq": int(clean(r[0])),
            "role": role,
            "doc_type_id": doc_type,
            "label_en": clean(r[1]),
            "label_ar": clean(r[2]),
            "requirement": req,
            "basis": clean(r[5]) if len(r) > 5 else "",
            "condition_text": "" if cond in ("-", "") else cond,
            "condition": derive_condition(cond),
            "alternatives": [],
            "fields_used": [],
            # 'Emirates ID or passport (DT-EID | DT-PASSPORT)' -> slot accepts several document types
            "accepted_doc_types": sorted(set([doc_type] + re.findall(r"DT-[A-Z0-9-]+[A-Z0-9]", cond))) if doc_type else [],
        }
        docs.append(doc)
    # alternative groups: consecutive 'A' rows form one group
    group: list[dict] = []
    for d in docs + [None]:  # type: ignore[list-item]
        if d is not None and d["requirement"] == "A":
            group.append(d)
            continue
        if group:
            roles = [g["role"] for g in group]
            for g in group:
                g["alternatives"] = [x for x in roles if x != g["role"]]
                g["alternative_group"] = "ALT_" + roles[0]
            group = []
    return docs


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "libs" / "idp-common"))
try:
    from idp_common.dsl import parse as _dsl_parse  # validate derived expressions with the real parser
except Exception:  # noqa: BLE001
    _dsl_parse = None


def derive_condition(text: str) -> str | None:
    expr = _derive_condition(text)
    if expr and _dsl_parse is not None:
        try:
            _dsl_parse(expr)
        except Exception:  # noqa: BLE001
            return None
    return expr


def _derive_condition(text: str) -> str | None:
    """Best-effort translation of a condition column into a DSL expression.

    Patterns seen in the BRD: '(app.has_subcontract = Y)', '(building_permit_type = modification)',
    'request_type = Renew'. Anything we cannot translate stays None (evaluated by the LLM
    rule judge from condition_text, and flagged in the registry for authoring)."""
    t = clean(text)
    if not t or t == "-":
        return None
    m = COND_APP_RX.search(t)
    expr = m.group(1) if m else None
    if expr is None:
        m2 = re.search(r"\(([a-z_]+\s*(?:=|!=|IN)\s*[^()]+)\)", t)
        expr = m2.group(1) if m2 else None
    if expr is None:
        # 'request_type = new (not present in the renewal sample - Q-25)' -> drop trailing note
        core = clean(re.sub(r"\([^)]*\)\s*$", "", t))
        core = clean(re.sub(r"\]\s+-\s+.*$", "]", core))
        m3 = re.match(r"^(app\.)?([a-z_]+)\s*(=|!=)\s*([A-Za-z0-9_][A-Za-z0-9_ -]*)$", core)
        if m3 and " and " not in core and " or " not in core:
            return f"app.{m3.group(2)} {'==' if m3.group(3) == '=' else '!='} {fmt_lit(m3.group(4))}"
        m4 = re.match(r"^(app\.)?([a-z_]+)\s+(NOT IN|IN)\s*\[([^\]]+)\]$", core)
        if m4:
            vals = [clean(v) for v in m4.group(4).split(",")]
            return f"app.{m4.group(2)} {m4.group(3)} [" + ", ".join(fmt_lit(v) for v in vals) + "]"
    if expr is None:
        return None
    expr = clean(expr)
    expr = re.sub(r"(?<![=!<>])=(?!=)", "==", expr)

    def quote(mo: re.Match) -> str:
        lhs, op, rhs = mo.group(1), mo.group(2), clean(mo.group(3))
        if not lhs.startswith("app."):
            lhs = "app." + lhs
        if " or " in rhs.lower():
            vals = [clean(v) for v in re.split(r"\s+or\s+", rhs, flags=re.I)]
            return f"{lhs} IN [" + ", ".join(fmt_lit(v) for v in vals) + "]"
        return f"{lhs} {op} {fmt_lit(rhs)}"

    expr = re.sub(r"((?:app\.)?[a-z_][a-z0-9_.]*)\s*(==|!=)\s*([^,;)]+)", quote, expr)
    return expr


def fmt_lit(v: str) -> str:
    v = clean(v).strip("'\"")
    if re.match(r"^-?\d+(\.\d+)?$", v):
        return v
    if v.upper() in ("Y", "YES", "TRUE"):
        return "true"
    if v.upper() in ("N", "NO", "FALSE"):
        return "false"
    return "'" + v + "'"


def apply_fields_used(s: dict, rows: list[list[str]]) -> None:
    by_role = {d["role"]: d for d in s["documents"]}
    for r in rows[1:]:
        if len(r) < 3:
            continue
        role = clean(r[0].split("\n")[0])
        d = by_role.get(role)
        if not d:
            continue
        used = clean(r[2])
        if used.lower().startswith("global rules only"):
            continue
        fields_part = re.sub(r"\(([A-Z0-9_-]+-R\d+[^)]*)\)", "", used)
        d["fields_used"] = split_fields(fields_part)
        d["used_by_rules"] = re.findall(r"[A-Z0-9_-]+-R\d{2}", used)


def parse_rules(s: dict, rows: list[list[str]]) -> list[dict]:
    rules = []
    for r in rows[1:]:
        if len(r) < 5:
            continue
        rid = clean(r[0])
        if not re.search(r"-R\d+", rid):
            continue
        rules.append(
            {
                "rule_id": rid,
                "seq": len(rules) + 1,
                "class": clean(r[1]),
                "condition": clean(r[2]),
                "expression": None,
                "on_fail": clean(r[3]).upper(),
                "error_code": clean(r[4]),
                "basis": clean(r[5]) if len(r) > 5 else "",
                "evaluation": "llm",
                "active": True,
                "version": 1,
            }
        )
    return rules


def finalise_service(s: dict) -> None:
    # fields used per rule: invert the documents' used_by_rules map
    for rule in s["rules"]:
        inputs = []
        for d in s["documents"]:
            if rule["rule_id"] in d.get("used_by_rules", []):
                inputs.append({"doc_role": d["role"], "fields": d["fields_used"]})
        rule["inputs"] = inputs
        rule["app_fields"] = sorted(set(re.findall(r"app\.([a-z_][a-z0-9_]*)", rule["condition"])))
    if not s["allowed_formats"]:
        s["allowed_formats"] = ["PDF", "JPG", "JPEG", "PNG", "DOC", "DOCX"]
    s["stp_eligible"] = {"yes": "Yes", "no": "No", "conditional": "Conditional"}.get(s["stp_eligible"].lower(), "No")
    lvl = s["ai_level"].lower()
    if lvl.startswith("not listed"):
        s["ai_level"] = "Not listed"
    elif lvl in ("none", "no", "no ai") or lvl.startswith("none"):
        s["ai_level"] = "None"
    s["version"] = 1


# --------------------------------------------------------------------------- main
def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", type=Path)
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "sdf" / "seed")
    a = ap.parse_args(argv)
    blocks = load_blocks(a.source)
    a.out.mkdir(parents=True, exist_ok=True)
    doc_types = parse_doc_types(blocks)
    params = parse_parameters(blocks)
    lists = parse_lists(blocks)
    grules = parse_global_rules(blocks)
    errors = parse_errors(blocks)
    slist = parse_service_list(blocks)
    services = parse_services(blocks, slist)
    known = {d["doc_type_id"] for d in doc_types}
    problems = []
    for s in services:
        for d in s["documents"]:
            if d["doc_type_id"] and d["doc_type_id"] not in known:
                problems.append(f"{s['service_id']}: unknown doc type {d['doc_type_id']}")
    meta = {"source": a.source.name, "brd_version": "0.4", "sdf_version": "0.4.0"}
    for name, data in (
        ("doc_types", doc_types),
        ("parameters", params),
        ("lists", lists),
        ("global_rules", grules),
        ("error_codes", errors),
        ("services", services),
    ):
        (a.out / f"{name}.json").write_text(json.dumps({"meta": meta, "items": data}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(
        f"doc_types={len(doc_types)} parameters={len(params)} lists={len(lists)} global_rules={len(grules)} "
        f"error_codes={len(errors)} services={len(services)} rules={sum(len(s['rules']) for s in services)} "
        f"documents={sum(len(s['documents']) for s in services)}"
    )
    for p in problems:
        print("WARN", p, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
