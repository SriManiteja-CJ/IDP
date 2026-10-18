"""Global rules G01-G31 (BRD 10.11), applied to every attachment of every service.

Each rule consumes the document-intelligence analysis of the attachment (or the set of
attachments, for completeness and consistency) and the resolved SDF bundle, and returns
rule results with status, confidence, evidence and message parameters."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

from idp_common.textmatch import match_status, name_similarity, norm_id
from idp_common.validators import parse_date

PARTY_ROLE_RX = re.compile(r"CONTRACTOR|CONSULT|SUBCON|AGENCY|SUPPLIER|TRANSPORT|COMPANY|LAB|INSURER|PROVIDER|DEMOLITION|NEIGHBOR|"
                           r"LANDLORD|ENGINEER|PARTNER|MEMBER|MANAGER|HEIR|DECEASED|DRIVER|SPEAKER|LIQUIDATOR|DEFENDANT|FACTORY|"
                           r"OTHER|PREVIOUS|OLD_|MAIN_|SECURITY|CCTV|CAMERA|VENUE|PRINCIPAL")
IDENTITY_TYPES = ("DT-EID", "DT-PASSPORT")
ISSUE_FIELDS = ("issue_date", "date", "report_date", "test_date", "inspection_date", "survey_date", "print_datetime", "capture_date",
                "contract_date", "declaration_date", "invoice_date", "treatment_date", "payment_date", "drawing_date", "lease_issue_date")


@dataclass
class Att:
    attachment_id: str
    slot_role: str
    file_name: str
    effective_role: str
    slot: dict | None
    analysis: dict = field(default_factory=dict)
    sha256: str | None = None
    status: str = "pending"
    remapped_from: str | None = None
    mismatched: bool = False  # confidently classified as a type the slot does not accept (G08 FAIL)

    @property
    def doc_type_id(self) -> str | None:
        return (self.analysis.get("extraction") or {}).get("doc_type_id")

    @property
    def fields(self) -> dict:
        return (self.analysis.get("extraction") or {}).get("fields") or {}

    def fv(self, name: str):
        f = self.fields.get(name) or {}
        return f.get("value")

    def fconf(self, name: str) -> float:
        return float((self.fields.get(name) or {}).get("confidence") or 0)

    def ev(self, name: str) -> dict:
        f = self.fields.get(name) or {}
        return {"doc_role": self.effective_role, "attachment_id": self.attachment_id, "field": name, "value": f.get("value"),
                "page": f.get("page"), "bbox": f.get("bbox"), "confidence": f.get("confidence")}

    @property
    def usable(self) -> bool:
        """The file passed intake (C0): readable, clean and in an accepted format."""
        a = self.analysis or {}
        i = a.get("intake") or {}
        return bool(a) and (i.get("integrity") or {}).get("ok", False) and (i.get("malware") or {}).get("clean") is not False \
            and i.get("format_allowed", True)

    def label(self, lang: str = "en") -> str:
        if self.slot:
            return self.slot.get("label_ar" if lang == "ar" else "label_en") or self.effective_role
        return self.file_name


class RuleBook:
    """Builds result dicts for global rules using the SDF definitions (outcome, error code, version)."""

    def __init__(self, bundle: dict) -> None:
        self.defs = {g["rule_id"]: g for g in bundle["global_rules"]}
        self.params = bundle["parameters"]

    def active(self, rid: str) -> bool:
        return self.defs.get(rid, {}).get("active", True)

    def r(self, rid: str, status: str, *, att: Att | None = None, doc_role: str | None = None, conf: float | None = None,
          evidence: list | None = None, reason: str | None = None, params: dict | None = None) -> dict:
        d = self.defs.get(rid, {})
        return {
            "rule_id": rid, "rule_version": d.get("version", 1), "class": d.get("class", "C0"), "scope": "global",
            "doc_role": doc_role or (att.effective_role if att else None), "attachment_id": att.attachment_id if att else None,
            "status": status, "outcome_on_fail": d.get("on_fail"), "confidence": round(conf, 3) if conf is not None else None,
            "error_code": d.get("error_code"), "evidence": evidence or [], "reason": reason, "evaluation": "builtin",
            "params": {"document": att.label("en") if att else (doc_role or ""), "document_ar": att.label("ar") if att else (doc_role or ""),
                       **(params or {})},
        }


def _accepted_types(slot: dict | None) -> set[str]:
    if not slot:
        return set()
    return set([slot.get("doc_type_id")] + list(slot.get("accepted_doc_types") or [])) - {None, ""}


# --------------------------------------------------------------------------- C0, C2-C5 per attachment
def attachment_rules(att: Att, bundle: dict, rb: RuleBook, submission: dt.date, allowed_formats: list[str]) -> list[dict]:
    out: list[dict] = []
    a = att.analysis
    P = rb.params
    intake = a.get("intake") or {}
    file = a.get("file") or {}
    if not a:
        out.append(rb.r("G04", "UNCERTAIN", att=att, reason="document analysis unavailable"))
        return out
    # --- C0 ---
    fmt = file.get("format", "?")
    fmt_ok = fmt in {f.upper() for f in allowed_formats} or (fmt == "JPG" and "JPEG" in allowed_formats)
    out.append(rb.r("G01", "PASS" if fmt_ok else "FAIL", att=att, conf=1.0,
                    evidence=[{"doc_role": att.effective_role, "field": "@format", "value": fmt}], params={"formats": ", ".join(allowed_formats)}))
    out.append(rb.r("G02", "PASS" if intake.get("size_ok", True) else "FAIL", att=att, conf=1.0,
                    evidence=[{"doc_role": att.effective_role, "field": "@size_mb", "value": file.get("size_mb")}],
                    params={"limit": P.get("P13", 10)}))
    mal = intake.get("malware") or {}
    out.append(rb.r("G03", "PASS" if mal.get("clean") is True else "FAIL" if mal.get("clean") is False else "UNCERTAIN",
                    att=att, conf=1.0, evidence=[{"doc_role": att.effective_role, "field": "@malware", "value": mal.get("signature") or mal.get("engine")}],
                    reason=mal.get("error")))
    integ = intake.get("integrity") or {}
    out.append(rb.r("G04", "PASS" if integ.get("ok") else "FAIL", att=att, conf=1.0, reason=integ.get("reason")))
    if not integ.get("ok") or mal.get("clean") is False or not fmt_ok:
        return out  # nothing further can be checked on this file
    dt_id = att.doc_type_id
    dtype = bundle["doc_types"].get(dt_id) or {}
    cls = a.get("classification") or {}
    # --- C2 ---
    conf_c = float(cls.get("confidence") or 0)
    detected = cls.get("doc_type_id")
    accepted = _accepted_types(att.slot)
    if att.slot is None:
        out.append(rb.r("G08", "FAIL", att=att, conf=conf_c, reason=f"slot {att.slot_role} is not part of this service",
                        params={"detected": detected}))
    elif conf_c >= P.get("P01", 0.85):
        if detected in accepted:
            out.append(rb.r("G08", "PASS", att=att, conf=conf_c,
                            reason=f"re-mapped from slot {att.remapped_from}" if att.remapped_from else None))
        else:
            name = next((d["name_en"] for d in bundle.get("doc_type_catalog", []) if d["doc_type_id"] == detected), detected)
            out.append(rb.r("G08", "FAIL", att=att, conf=conf_c, reason=f"detected {detected}, slot expects {sorted(accepted)}",
                            evidence=[{"doc_role": att.effective_role, "field": "@doc_type", "value": detected, "confidence": conf_c}],
                            params={"detected": name}))
    else:
        out.append(rb.r("G08", "NOT_APPLICABLE", att=att, conf=conf_c, reason="classification below threshold (see G09)"))
    out.append(rb.r("G09", "PASS" if conf_c >= P.get("P01", 0.85) else "FAIL", att=att, conf=conf_c,
                    evidence=[{"doc_role": att.effective_role, "field": "@doc_type", "value": detected, "confidence": conf_c,
                               "alternatives": cls.get("alternatives")}]))
    # --- C3 ---
    q = a.get("quality") or {}
    out.append(rb.r("G10", "PASS" if q.get("legible", True) else "FAIL", att=att, conf=1.0, reason="; ".join(q.get("issues") or []) or None,
                    evidence=[{"doc_role": att.effective_role, "field": "@quality", "value": q.get("min_effective_dpi")}]))
    ex = a.get("extraction") or {}
    miss, low = ex.get("mandatory_missing") or [], ex.get("low_confidence") or []
    mconfs = [v.get("confidence") or 0 for v in (ex.get("fields") or {}).values() if v.get("mandatory") and v.get("value") not in (None, "", [])]
    st = "PASS" if not miss and not low else "FAIL"
    out.append(rb.r("G11", st, att=att, conf=min(mconfs) if mconfs else 0.0,
                    reason=(f"missing: {', '.join(miss)}" if miss else "") + (f" low confidence: {', '.join(low)}" if low else "") or None,
                    evidence=[att.ev(f) for f in (miss + low)[:8]]))
    lang = (a.get("language") or {}).get("language")
    if lang in ("ar", "en", "mixed"):
        out.append(rb.r("G12", "PASS", att=att, conf=1.0, evidence=[{"doc_role": att.effective_role, "field": "@language", "value": lang}]))
    elif lang == "unknown" or not lang:
        out.append(rb.r("G12", "NOT_APPLICABLE", att=att, reason="no readable text (image / photograph)"))
    else:
        out.append(rb.r("G12", "FAIL", att=att, conf=0.9, evidence=[{"doc_role": att.effective_role, "field": "@language", "value": lang}]))
    # --- C4 ---
    qr = a.get("qr") or {}
    ver = a.get("verification") or {}
    is_edoc = bool(dtype.get("e_document"))
    if qr.get("decoded"):
        iq = ver.get("issuer_qr") or {}
        if iq.get("available") is False:
            out.append(rb.r("G13", "UNCERTAIN", att=att, reason="issuer verification service unavailable"))
        elif iq.get("resolved") and iq.get("payload_matches_document") is not False:
            out.append(rb.r("G13", "PASS", att=att, conf=0.97, evidence=[{"doc_role": att.effective_role, "field": "@qr", "value": iq.get("number")}]))
        else:
            out.append(rb.r("G13", "FAIL", att=att, conf=0.95, reason=iq.get("reason") or "QR payload does not match the document",
                            evidence=[{"doc_role": att.effective_role, "field": "@qr", "value": (qr.get("codes") or [{}])[0].get("payload")}]))
    else:
        out.append(rb.r("G13", "NOT_APPLICABLE", att=att, reason="no decodable QR code"))
    if dtype.get("qr") == "E":
        out.append(rb.r("G14", "PASS" if qr.get("decoded") else "FAIL", att=att, conf=0.95,
                        reason=None if qr.get("decoded") else ("QR present but unreadable" if qr.get("present") else "QR expected but not found")))
    else:
        out.append(rb.r("G14", "NOT_APPLICABLE", att=att))
    for rid, key, flag in (("G15", "stamp", "stamp"), ("G16", "signature", "sign")):
        if dtype.get(flag) == "E" and not is_edoc:
            d = a.get(key) or {}
            c = float(d.get("confidence") or 0)
            if d.get("present"):
                out.append(rb.r(rid, "PASS", att=att, conf=c, evidence=[{"doc_role": att.effective_role, "field": f"@{key}",
                                                                          "bbox": (d.get("detections") or [{}])[0].get("bbox"),
                                                                          "page": (d.get("detections") or [{}])[0].get("page")}]))
            else:
                out.append(rb.r(rid, "FAIL", att=att, conf=c, reason=f"{key} expected but not detected", params={"signatory": "the issuer"}))
        else:
            out.append(rb.r(rid, "NOT_APPLICABLE", att=att, reason="e-document (verified via Digital UAQ)" if is_edoc else None))
    tamper = (a.get("tamper") or {}).get("score")
    if tamper is None:
        out.append(rb.r("G17", "UNCERTAIN", att=att, reason="forensics not available"))
        out.append(rb.r("G18", "NOT_APPLICABLE", att=att))
    else:
        p16, p17 = P.get("P16", 0.8), P.get("P17", 0.5)
        sig = (a.get("tamper") or {}).get("signals") or []
        ev = [{"doc_role": att.effective_role, "field": "@tamper_score", "value": tamper, "signals": sig[:5]}]
        out.append(rb.r("G17", "FAIL" if tamper >= p16 else "PASS", att=att, conf=0.9, evidence=ev, reason="; ".join(sig[:3]) or None))
        out.append(rb.r("G18", "FAIL" if p17 <= tamper < p16 else "PASS", att=att, conf=0.9, evidence=ev))
    iss = ver.get("issuer") or {}
    if iss.get("accepted") is True:
        out.append(rb.r("G19", "PASS", att=att, conf=0.9, evidence=[{"doc_role": att.effective_role, "field": "issuing_authority", "value": iss.get("name")}]))
    elif iss.get("accepted") is False:
        out.append(rb.r("G19", "FAIL", att=att, conf=0.85, evidence=[{"doc_role": att.effective_role, "field": "issuing_authority", "value": iss.get("name")}],
                        params={"issuer": dtype.get("accepted_issuers", "")}))
    else:
        out.append(rb.r("G19", "NOT_APPLICABLE", att=att, reason=iss.get("note")))
    # G20 (reuse) is evaluated by the pipeline with a database lookup
    # --- C5 ---
    dig = ver.get("digital_uaq") or {}
    exp_val = dig.get("expiry_date") or att.fv("expiry_date")
    exp_src_conf = 1.0 if dig.get("expiry_date") else att.fconf("expiry_date")
    if dtype.get("exp") and dt_id != "DT-TL-EXPIRED":
        exp = parse_date(exp_val)
        if exp:
            limit = submission + dt.timedelta(days=int(P.get("P06", 0) or 0))
            out.append(rb.r("G21", "PASS" if exp >= limit else "FAIL", att=att, conf=exp_src_conf, evidence=[att.ev("expiry_date")],
                            params={"expiry_date": exp.isoformat()}))
            out.append(rb.r("G24", "PASS", att=att, conf=exp_src_conf))
        else:
            out.append(rb.r("G21", "NOT_APPLICABLE", att=att, reason="expiry date not found (G24)"))
            out.append(rb.r("G24", "FAIL", att=att, conf=0.0, evidence=[att.ev("expiry_date")]))
    else:
        out.append(rb.r("G21", "NOT_APPLICABLE", att=att))
        out.append(rb.r("G24", "NOT_APPLICABLE", att=att))
    issue_field = next((f for f in ISSUE_FIELDS if parse_date(att.fv(f))), None)
    issue = parse_date(dig.get("document_date")) or (parse_date(att.fv(issue_field)) if issue_field else None)
    if issue:
        out.append(rb.r("G22", "PASS" if issue <= submission else "FAIL", att=att, conf=att.fconf(issue_field) if issue_field else 1.0,
                        evidence=[att.ev(issue_field)] if issue_field else []))
    else:
        out.append(rb.r("G22", "NOT_APPLICABLE", att=att, reason="no issue date on document"))
    max_param = dtype.get("max_age_param")
    if not dtype.get("exp") and max_param:
        max_days = int(P.get(max_param, 0) or 0)
        printed_exp = parse_date(att.fv("expiry_date"))
        if printed_exp:  # a printed validity date overrides the maximum age (11.3 note for site plans)
            out.append(rb.r("G23", "PASS" if printed_exp >= submission else "FAIL", att=att, conf=att.fconf("expiry_date"),
                            evidence=[att.ev("expiry_date")], params={"max_age": max_days}))
        elif issue:
            age = (submission - issue).days
            out.append(rb.r("G23", "PASS" if age <= max_days else "FAIL", att=att, conf=att.fconf(issue_field) if issue_field else 1.0,
                            evidence=[att.ev(issue_field)] if issue_field else [], reason=f"age {age} days, limit {max_days} ({max_param})",
                            params={"max_age": max_days}))
        else:
            out.append(rb.r("G23", "UNCERTAIN", att=att, conf=0.0, reason="issue date needed for maximum-age check not found",
                            params={"max_age": max_days}))
    else:
        out.append(rb.r("G23", "NOT_APPLICABLE", att=att))
    # --- G30 Digital UAQ e-document verification ---
    if dtype.get("verify") == "DIGITAL_UAQ":
        if not dig or dig.get("available") is False:
            out.append(rb.r("G30", "UNCERTAIN", att=att, reason="Digital UAQ verification service unavailable", params={"number": ver.get("document_number")}))
        elif not dig.get("found"):
            out.append(rb.r("G30", "FAIL", att=att, conf=0.95, reason=f"number {dig.get('number')} not found ({dig.get('status')})",
                            params={"number": ver.get("document_number") or dig.get("number")}))
        else:
            ok = dig.get("status") in ("active", "completed", "issued") or dt_id == "DT-TL-EXPIRED"
            ok = ok and dig.get("profile_match", True) and dig.get("hash_match") is not False
            out.append(rb.r("G30", "PASS" if ok else "FAIL", att=att, conf=0.97,
                            reason=None if ok else f"status {dig.get('status')}; mismatches {dig.get('mismatches')}; hash_match {dig.get('hash_match')}",
                            evidence=[{"doc_role": att.effective_role, "source": "digital_uaq", "field": "@verification", "value": dig.get("number"),
                                       "status": dig.get("status"), "anchor": dig.get("anchor")}],
                            params={"number": dig.get("number")}))
    else:
        out.append(rb.r("G30", "NOT_APPLICABLE", att=att))
    return out


# --------------------------------------------------------------------------- C6 consistency
def consistency_rules(atts: list[Att], app: dict, rb: RuleBook) -> list[dict]:
    out: list[dict] = []
    P = rb.params
    applicant = app.get("applicant") or {}
    data = app.get("application_data") or {}
    usable = [a for a in atts if a.usable]
    # G25 / G26 applicant identity
    ids = [a for a in usable if a.doc_type_id in IDENTITY_TYPES and not PARTY_ROLE_RX.search(a.effective_role)]
    if not ids:
        out.append(rb.r("G25", "NOT_APPLICABLE", doc_role="*", reason="no applicant identity document attached"))
        out.append(rb.r("G26", "NOT_APPLICABLE", doc_role="*"))
    for a in ids:
        doc_id = a.fv("id_number") or a.fv("passport_no")
        app_id = applicant.get("emirates_id") if a.doc_type_id == "DT-EID" else applicant.get("passport_no")
        names = [x for x in (a.fv("name_en"), a.fv("name_ar"),
                             f"{a.fv('given_names') or ''} {a.fv('surname') or ''}".strip() or None) if x]
        app_names = [x for x in (applicant.get("name_en"), applicant.get("name_ar")) if x]
        sim = max((name_similarity(n, m) for n in names for m in app_names), default=0.0)
        ev = [a.ev("id_number" if a.doc_type_id == "DT-EID" else "passport_no"), a.ev("name_en"),
              {"source": "application", "field": "applicant", "value": {"id": app_id, "name": applicant.get("name_en")}},
              {"check": "name_similarity", "score": sim}]
        id_ok = None if not (doc_id and app_id) else norm_id(doc_id) == norm_id(app_id)
        ms = match_status(sim, P.get("P04", 0.9), P.get("P05", 0.75))
        conf = min(a.fconf("name_en") or a.fconf("surname") or 0.9, a.fconf("id_number") or a.fconf("passport_no") or 0.9)
        if id_ok is False or ms == "MISMATCH":
            out.append(rb.r("G25", "FAIL", att=a, conf=conf, evidence=ev, reason=f"id match {id_ok}, name similarity {sim:.2f}"))
            out.append(rb.r("G26", "NOT_APPLICABLE", att=a))
        elif ms == "GREY":
            out.append(rb.r("G25", "NOT_APPLICABLE", att=a, reason="grey band (G26)"))
            out.append(rb.r("G26", "FAIL", att=a, conf=conf, evidence=ev, reason=f"name similarity {sim:.2f} in grey band"))
        else:
            out.append(rb.r("G25", "PASS", att=a, conf=conf, evidence=ev))
            out.append(rb.r("G26", "PASS", att=a, conf=conf, evidence=ev))
    # G27 establishment identity
    if applicant.get("type") == "Establishment":
        tls = [a for a in usable if a.doc_type_id in ("DT-TL",) and not PARTY_ROLE_RX.search(a.effective_role)]
        if not tls:
            out.append(rb.r("G27", "NOT_APPLICABLE", doc_role="*", reason="no applicant trade licence attached"))
        for a in tls:
            lic_ok = None if not (a.fv("license_no") and applicant.get("trade_license_no")) else norm_id(a.fv("license_no")) == norm_id(applicant["trade_license_no"])
            sim = max((name_similarity(a.fv(f), applicant.get("establishment_name"), strip_legal=True)
                       for f in ("trade_name_en", "trade_name_ar") if a.fv(f) and applicant.get("establishment_name")), default=None)
            ev = [a.ev("license_no"), a.ev("trade_name_en"),
                  {"source": "application", "field": "applicant.trade_license_no", "value": applicant.get("trade_license_no")},
                  {"check": "name_similarity", "score": sim}]
            if lic_ok is False or (sim is not None and sim < P.get("P05", 0.75)):
                out.append(rb.r("G27", "FAIL", att=a, conf=a.fconf("license_no"), evidence=ev))
            elif sim is not None and sim < P.get("P04", 0.9):
                out.append(rb.r("G27", "UNCERTAIN", att=a, conf=a.fconf("license_no"), evidence=ev, reason=f"trade name similarity {sim:.2f}"))
            elif lic_ok is None and sim is None:
                out.append(rb.r("G27", "UNCERTAIN", att=a, conf=0.0, evidence=ev, reason="licence number / name not extracted"))
            else:
                out.append(rb.r("G27", "PASS", att=a, conf=a.fconf("license_no") or 0.9, evidence=ev))
    else:
        out.append(rb.r("G27", "NOT_APPLICABLE", doc_role="*", reason="applicant is an individual"))
    # G28 plot / location identifiers
    for key, app_keys in (("plot_no", ("plot_no",)), ("parcel_id", ("parcel_id",))):
        vals = []
        for a in usable:
            for f in (key, "subject_plot_no") if key == "plot_no" else (key,):
                v = a.fv(f)
                if v:
                    vals.append((norm_id(v), a, f))
        for k in app_keys:
            if data.get(k):
                vals.append((norm_id(data[k]), None, k))
        if len(vals) >= 2:
            ref = next((v for v in vals if v[1] is None), vals[0])[0]
            bad = [v for v in vals if v[0] != ref]
            ev = [(v[1].ev(v[2]) if v[1] else {"source": "application", "field": v[2], "value": data.get(v[2])}) for v in vals]
            if bad:
                for v in bad:
                    if v[1] is not None:
                        out.append(rb.r("G28", "FAIL", att=v[1], conf=v[1].fconf(v[2]), evidence=ev, reason=f"{key} {v[0]} differs from {ref}"))
                if all(v[1] is None for v in bad):
                    out.append(rb.r("G28", "FAIL", doc_role="*", conf=0.9, evidence=ev, reason=f"{key} differs from application"))
            else:
                out.append(rb.r("G28", "PASS", doc_role="*", conf=min((v[1].fconf(v[2]) for v in vals if v[1]), default=1.0), evidence=ev,
                                params={"document": key}))
    if not any(r["rule_id"] == "G28" for r in out):
        out.append(rb.r("G28", "NOT_APPLICABLE", doc_role="*", reason="no plot / parcel identifiers to compare"))
    # G29 referenced permit / certificate / vehicle numbers
    pairs = []
    for a in usable:
        if a.doc_type_id in ("DT-BP", "DT-MUN-PERMIT") and a.fv("permit_no"):
            for k in ("building_permit_no", "existing_permit_no", "permit_no"):
                if data.get(k):
                    pairs.append((a, "permit_no", k))
                    break
        if a.doc_type_id == "DT-BP-SUB" and a.fv("main_permit_no") and data.get("building_permit_no"):
            pairs.append((a, "main_permit_no", "building_permit_no"))
        if (a.doc_type_id or "").startswith("DT-VEH") and a.fv("plate_no"):
            for k in ("vehicle_plate", "equipment_plate_or_serial"):
                if data.get(k):
                    pairs.append((a, "plate_no", k))
                    break
    for a, f, k in pairs:
        ok = norm_id(a.fv(f)) == norm_id(data[k])
        out.append(rb.r("G29", "PASS" if ok else "FAIL", att=a, conf=a.fconf(f),
                        evidence=[a.ev(f), {"source": "application", "field": k, "value": data[k]}], params={"reference": f"{k} {data[k]}"}))
    if not pairs:
        out.append(rb.r("G29", "NOT_APPLICABLE", doc_role="*", reason="no referenced numbers to compare"))
    return out
