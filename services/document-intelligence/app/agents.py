"""Document-intelligence agents and the per-document agent graph.

    intake(C0) -> preprocess -> ocr -> classify(C2) -> extract(C3) -> verify(C4) -> assemble
                           \-> qr(C4) ---------------------------------/
                           \-> stamp_signature(C4) -------------------/
                           \-> forensics(C4) -------------------------/
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time

from idp_common.agents import Agent, AgentContext, AgentGraph, AgentResult, Node, register_agent
from idp_common.llm import LLMUnavailable, image_part
from idp_common.textmatch import fuzzy_in, normalise

from .engines import classify as clf
from .engines import extract as ext
from .engines import files, forensics, pages, vision

log = logging.getLogger("docintel.agents")

NUMBER_FIELDS = ("license_no", "permit_no", "contract_no", "reference_no", "certificate_no", "classification_no", "receipt_no",
                 "engineer_number", "noc_no", "report_no", "request_no", "policy_no", "declaration_no", "bol_no", "registration_no")


def R(ctx: AgentContext) -> dict:
    return ctx.state["result"]


@register_agent
class FileIntakeAgent(Agent):
    name = "file_intake"
    title = "File intake & malware scan"
    description = "Sniffs the real format, checks size, opens the file (corruption / password), scans for malware (G01-G04)."
    check_class = "C0"

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = ctx.state
        data: bytes = st["data"]
        fmt = files.sniff_format(data, st.get("file_name", ""))
        size_mb = len(data) / (1024 * 1024)
        allowed = st.get("allowed_formats") or ["PDF", "JPG", "JPEG", "PNG", "DOC", "DOCX"]
        integrity = await asyncio.to_thread(files.check_integrity, data, fmt)
        scan = await ctx.tool("malware_scan", lambda: files.malware_scan(data, st.get("clamd_host"), st.get("clamd_port", 3310)),
                              input={"bytes": len(data)})
        declared = (st.get("mime_type") or "").lower()
        mismatch = bool(declared) and not any(x in declared for x in {"PDF": ["pdf"], "JPEG": ["jpeg", "jpg"], "PNG": ["png"],
                                                                       "DOCX": ["word", "officedocument"], "DOC": ["msword"]}.get(fmt, [fmt.lower()]))
        R(ctx)["file"] = {"name": st.get("file_name"), "format": files.normalise_format(fmt), "declared_mime": st.get("mime_type"),
                          "mime_mismatch": mismatch, "size_bytes": len(data), "size_mb": round(size_mb, 3),
                          "sha256": hashlib.sha256(data).hexdigest(), "pages": integrity.get("pages", 0)}
        R(ctx)["intake"] = {
            "format_allowed": files.format_allowed(fmt, allowed), "allowed_formats": allowed,
            "size_ok": size_mb <= float(st.get("max_file_size_mb", 10)), "max_file_size_mb": st.get("max_file_size_mb", 10),
            "integrity": integrity, "malware": scan,
            "machine_readable": fmt in ("PDF", "JPEG", "PNG", "TIFF", "DOCX"),
        }
        st["fmt"] = fmt
        ok = integrity["ok"] and scan.get("clean") is not False
        if scan.get("clean") is False:
            return AgentResult("error", f"malware detected: {scan.get('signature')}", {"format": fmt})
        return AgentResult("ok" if ok else "warning", f"{fmt}, {size_mb:.2f} MB, {integrity.get('pages', 0)} page(s)"
                           + ("" if integrity["ok"] else f" - {integrity['reason']}"), {"format": fmt})


@register_agent
class PreprocessAgent(Agent):
    name = "preprocess"
    title = "Page rendering & quality"
    description = "Renders pages, reads the PDF text layer, measures resolution, blur and glare (G10)."

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = ctx.state
        fmt = st["fmt"]
        if not R(ctx)["intake"]["integrity"]["ok"]:
            st["pages"] = []
            return AgentResult("skipped", "file could not be opened")
        pgs = await asyncio.to_thread(pages.render, st["data"], fmt, st.get("max_pages", 12))
        qs = [await asyncio.to_thread(pages.quality, p) for p in pgs]
        st["pages"] = pgs
        min_dpi = min((p.effective_dpi for p in pgs), default=0)
        issues = []
        for p, q in zip(pgs, qs):
            if p.text_source != "pdf_text":
                if q["blur_variance"] < 60:
                    issues.append(f"page {p.number}: blurred")
                if q["glare_ratio"] > 0.35 and q["contrast"] < 35:
                    issues.append(f"page {p.number}: glare / washed out")
        dpi_min = float(st.get("min_scan_dpi", 200))
        if min_dpi and min_dpi < dpi_min:
            issues.append(f"effective resolution {min_dpi:.0f} dpi below {dpi_min:.0f}")
        R(ctx)["quality"] = {"pages": [{"page": p.number, "width_px": p.width_px, "height_px": p.height_px, **p.quality} for p in pgs],
                             "min_effective_dpi": min_dpi, "legible": not issues, "issues": issues}
        if st.get("store_pages") and st.get("store"):
            uris = []
            for p in pgs[:12]:
                uris.append(await st["store"].put(f"pages/{st['analysis_id']}/{p.number}.png", await asyncio.to_thread(pages.page_png, p), "image/png"))
            R(ctx)["page_images"] = uris
        return AgentResult("ok" if not issues else "warning", f"{len(pgs)} page(s), min {min_dpi:.0f} dpi" + (f"; {len(issues)} issue(s)" if issues else ""))


@register_agent
class OCRAgent(Agent):
    name = "ocr"
    title = "Bilingual OCR"
    description = "Uses the PDF text layer when present, otherwise Tesseract (Arabic + English) with word boxes and confidence (FR-003/004)."

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = ctx.state
        pgs = st.get("pages") or []
        if st["fmt"] == "DOCX":
            st["text"] = files.docx_text(st["data"])
            R(ctx)["text_source"] = "docx"
            R(ctx)["ocr_confidence"] = 1.0
        else:
            need = [p for p in pgs if p.text_source != "pdf_text"]
            if need and pages.ocr_available():
                for p in need:
                    await ctx.tool("tesseract", lambda p=p: asyncio.to_thread(pages.ocr_page, p), input={"page": p.number},
                                   langs=pages.tesseract_langs())
            st["text"] = "\n\f\n".join(p.text for p in pgs)
            confs = [p.ocr_confidence if p.text_source == "ocr" else 1.0 for p in pgs if p.text_source != "none"]
            R(ctx)["text_source"] = "pdf_text" if pgs and all(p.text_source == "pdf_text" for p in pgs) else (
                "ocr" if any(p.text_source == "ocr" for p in pgs) else "none")
            R(ctx)["ocr_confidence"] = round(min(confs), 3) if confs else 0.0
        lang = pages.detect_language(st["text"])
        R(ctx)["language"] = lang
        R(ctx)["text_chars"] = len(st["text"])
        R(ctx)["text_excerpt"] = st["text"][:1500]
        if not st["text"].strip():
            return AgentResult("warning", "no text could be read")
        return AgentResult("ok", f"{len(st['text'])} chars via {R(ctx)['text_source']}, language {lang['language']}, "
                                 f"confidence {R(ctx)['ocr_confidence']}")


VLM_CLASSIFY = """You classify UAE government service attachments. Choose the single best document type from the candidates.
Return JSON {"doc_type_id": "...", "confidence": 0..1, "sides": "front|back|both|na", "reason": "..."}."""


@register_agent
class ClassificationAgent(Agent):
    name = "classify"
    title = "Document classification"
    description = "Hybrid lexical + semantic (pgvector RAG) + vision-language classification against the SDF document library (C2, G08/G09)."
    check_class = "C2"

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = ctx.state
        text = st.get("text", "")
        library: list[dict] = st["library"]
        expected = st.get("expected_doc_type")
        lex = clf.lexical_scores(text, library)
        semantic = None
        if st.get("semantic_search") and text.strip():
            try:
                semantic = await st["semantic_search"](text[:2000])
            except Exception as e:  # noqa: BLE001
                log.info("semantic search unavailable: %s", e)
        vlm = None
        llm = st.get("llm")
        top_ids = [x["doc_type_id"] for x in lex[:8]]
        for c in [expected] + list(st.get("candidate_doc_types") or []):
            if c and c not in top_ids:
                top_ids.append(c)
        if llm is not None and st.get("pages"):
            names = {d["doc_type_id"]: d["name_en"] for d in library}
            cands = "\n".join(f"- {i}: {names.get(i, i)}" for i in top_ids)
            msg = [{"type": "text", "text": f"Candidates:\n{cands}\n\nUploaded as: {expected}\n\nOCR text (excerpt):\n{text[:2500]}"},
                   image_part(pages.page_jpeg(st["pages"][0], 1024), "image/jpeg")]
            try:
                data, _ = await llm.json([{"role": "system", "content": VLM_CLASSIFY}, {"role": "user", "content": msg}],
                                         purpose="docintel.classify", max_tokens=300)
                if isinstance(data, dict) and not data.get("_mock") and data.get("doc_type_id") in names:
                    vlm = data
            except (LLMUnavailable, ValueError) as e:
                log.info("vlm classify unavailable: %s", e)
        res = clf.ensemble(lex, semantic, vlm, expected)
        res["vlm"] = vlm
        res["expected_doc_type"] = expected
        res["top_lexical"] = lex[:5]
        if expected and res["doc_type_id"] != expected:
            # accept alternatives of the slot (e.g. EID or passport) as matches
            if res["doc_type_id"] in (st.get("accepted_doc_types") or []):
                res["matches_expected"] = True
        R(ctx)["classification"] = res
        st["doc_type_id"] = res["doc_type_id"]
        status = "ok" if res["confidence"] >= float(st.get("conf_classification", 0.85)) else "warning"
        return AgentResult(status, f"{res['doc_type_id']} ({res['confidence']:.2f}, {res['method']})",
                           {"doc_type_id": res["doc_type_id"], "confidence": res["confidence"]})


VLM_EXTRACT = """You extract fields from a UAE government document. Use ISO dates (YYYY-MM-DD). Keep names as printed
(Arabic or English). For lists return JSON arrays. If a field is not on the document return null.
Return JSON {"fields": {"<name>": {"value": ..., "confidence": 0..1, "page": n}}}."""


@register_agent
class ExtractionAgent(Agent):
    name = "extract"
    title = "Field extraction"
    description = "Extracts every field of the document type with value, confidence, page and bounding box (C3, G11)."
    check_class = "C3"

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = ctx.state
        lib = {d["doc_type_id"]: d for d in st["library"]}
        cls = R(ctx).get("classification") or {}
        conf_min = float(st.get("conf_classification", 0.85))
        dt_id = cls.get("doc_type_id") if (cls.get("confidence") or 0) >= conf_min else (st.get("expected_doc_type") or cls.get("doc_type_id"))
        if cls.get("matches_expected") is False and (cls.get("confidence") or 0) < conf_min and st.get("expected_doc_type"):
            dt_id = st["expected_doc_type"]
        dt = lib.get(dt_id) or {}
        flds = list(dt.get("fields") or [])
        for extra in st.get("extra_fields") or []:
            if extra not in {f["name"] for f in flds}:
                flds.append({"name": extra, "mandatory": False})
        if "issuing_authority" not in {f["name"] for f in flds}:
            flds.append({"name": "issuing_authority", "mandatory": False})
        text = st.get("text", "")
        heur = ext.heuristic_extract(text, flds)
        vlm_fields = None
        llm = st.get("llm")
        if llm is not None and st.get("pages") and flds:
            spec = "\n".join(f"- {f['name']} ({ext.field_type(f['name'], f.get('type'))}){' *' if f.get('mandatory') else ''}" for f in flds)
            msg = [{"type": "text", "text": f"Document type: {dt.get('name_en', dt_id)}\nFields (* = mandatory):\n{spec}\n\nOCR text:\n{text[:5000]}"}]
            for p in st["pages"][:2]:
                msg.append(image_part(pages.page_jpeg(p, 1280), "image/jpeg"))
            try:
                data, _ = await llm.json([{"role": "system", "content": VLM_EXTRACT}, {"role": "user", "content": msg}],
                                         purpose="docintel.extract", max_tokens=1500)
                if isinstance(data, dict) and not data.get("_mock") and isinstance(data.get("fields"), dict):
                    vlm_fields = {k: (v if isinstance(v, dict) else {"value": v, "confidence": 0.8}) for k, v in data["fields"].items()}
            except (LLMUnavailable, ValueError) as e:
                log.info("vlm extract unavailable: %s", e)
        page_conf = R(ctx).get("ocr_confidence") or 0.0
        page_conf = 1.0 if R(ctx).get("text_source") in ("pdf_text", "docx") else min(1.0, 0.15 + page_conf)
        merged = ext.merge_extractions(flds, heur, vlm_fields, st.get("pages") or [], page_conf)
        thr = float(st.get("conf_extraction", 0.85))
        missing = [k for k, v in merged.items() if v.get("mandatory") and v.get("value") in (None, "", [])]
        low = [k for k, v in merged.items() if v.get("mandatory") and v.get("value") not in (None, "", []) and v["confidence"] < thr]
        R(ctx)["extraction"] = {"doc_type_id": dt_id, "fields": merged, "mandatory_missing": missing, "low_confidence": low,
                                "method": "vlm+heuristic" if vlm_fields else "heuristic", "threshold": thr}
        n_ok = sum(1 for v in merged.values() if v.get("value") not in (None, "", []))
        status = "ok" if not missing and not low else "warning"
        return AgentResult(status, f"{n_ok}/{len(merged)} fields; missing {len(missing)}, low-confidence {len(low)}",
                           {"fields": n_ok, "missing": missing, "low": low})


@register_agent
class QRAgent(Agent):
    name = "qr"
    title = "QR / barcode reader"
    description = "Detects and decodes QR codes on every page (G13 / G14)."
    check_class = "C4"

    async def run(self, ctx: AgentContext) -> AgentResult:
        found = []
        for p in (ctx.state.get("pages") or [])[:6]:
            for q in await asyncio.to_thread(vision.detect_qr, p.image):
                found.append({**q, "page": p.number})
        R(ctx)["qr"] = {"present": bool(found), "decoded": any(q["decoded"] for q in found), "codes": found}
        return AgentResult("ok", f"{len(found)} code(s), {sum(1 for q in found if q['decoded'])} decoded")


@register_agent
class StampSignatureAgent(Agent):
    name = "stamp_signature"
    title = "Stamp & signature detector"
    description = "Detects official stamps / seals and hand signatures (G15 / G16)."
    check_class = "C4"

    async def run(self, ctx: AgentContext) -> AgentResult:
        pgs = ctx.state.get("pages") or []
        sel = pgs[:2] + [p for p in pgs[-2:] if p not in pgs[:2]]
        stamps, sigs = [], []
        for p in sel:
            s = await asyncio.to_thread(vision.detect_stamps, p.image)
            g = await asyncio.to_thread(vision.detect_signatures, p.image, s)
            stamps += [{**x, "page": p.number} for x in s]
            sigs += [{**x, "page": p.number} for x in g]
        st_conf = max((x["confidence"] for x in stamps), default=0.0)
        sg_conf = max((x["confidence"] for x in sigs), default=0.0)
        text = ctx.state.get("text", "").lower()
        # an e-document statement explains the absence of signatures (BRD 10.14)
        e_doc_statement = "issued without signature" in text or "certified e-document" in text
        R(ctx)["stamp"] = {"present": st_conf >= 0.6, "confidence": round(st_conf if st_conf >= 0.6 else 1 - st_conf * 0.5, 3),
                           "detections": stamps[:5]}
        R(ctx)["signature"] = {"present": sg_conf >= 0.6, "confidence": round(sg_conf if sg_conf >= 0.6 else 1 - sg_conf * 0.5, 3),
                               "detections": sigs[:5], "e_document_statement": e_doc_statement}
        return AgentResult("ok", f"stamp {'yes' if st_conf >= 0.6 else 'no'} ({st_conf:.2f}), signature {'yes' if sg_conf >= 0.6 else 'no'} ({sg_conf:.2f})")


@register_agent
class ForensicsAgent(Agent):
    name = "forensics"
    title = "Image forensics"
    description = "Tamper score from error-level analysis, copy-move, metadata edits, incremental updates and fonts (G17 / G18)."
    check_class = "C4"

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = ctx.state
        if not st.get("pages") and st["fmt"] != "PDF":
            R(ctx)["tamper"] = {"score": None, "signals": ["not analysed"]}
            return AgentResult("skipped", "no pages")
        res = await asyncio.to_thread(forensics.tamper_assessment, st["data"], st["fmt"], st.get("pages") or [])
        R(ctx)["tamper"] = res
        return AgentResult("ok" if res["score"] < 0.5 else "warning", f"tamper score {res['score']}" + (f": {'; '.join(res['signals'][:3])}" if res["signals"] else ""))


@register_agent
class VerificationAgent(Agent):
    name = "verify"
    title = "Issuer & Digital UAQ verification"
    description = "Verifies QR payloads with the issuer, UAQ e-documents with the Digital UAQ verification service and checks the issuing authority (G13, G19, G30)."
    check_class = "C4"

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = ctx.state
        res = R(ctx)
        lib = {d["doc_type_id"]: d for d in st["library"]}
        dt_id = res.get("extraction", {}).get("doc_type_id")
        dt = lib.get(dt_id, {})
        fields = res.get("extraction", {}).get("fields", {})
        number = next((fields[f]["value"] for f in NUMBER_FIELDS if fields.get(f, {}).get("value")), None)
        integ = st.get("integration")
        out: dict = {"verify_method": dt.get("verify"), "document_number": number}
        codes = [q for q in res.get("qr", {}).get("codes", []) if q.get("decoded")]
        if codes and integ is not None:
            try:
                v = await ctx.tool("issuer_qr_verify", lambda: integ.post("/v1/issuers/verify", json={
                    "payload": codes[0]["payload"], "doc_type_id": dt_id, "extracted_number": number}), input={"payload": codes[0]["payload"][:200]})
                out["issuer_qr"] = v
            except Exception as e:  # noqa: BLE001
                out["issuer_qr"] = {"available": False, "error": str(e)[:300]}
        if dt.get("verify") == "DIGITAL_UAQ" and integ is not None:
            payload = {"doc_type_id": dt_id, "number": number, "sha256": res["file"]["sha256"],
                       "qr_payload": codes[0]["payload"] if codes else None,
                       "extracted": {k: v.get("value") for k, v in fields.items() if v.get("value") is not None}}
            try:
                out["digital_uaq"] = await ctx.tool("digital_uaq_verify", lambda: integ.post("/v1/digital-uaq/verify", json=payload),
                                                    input={"doc_type_id": dt_id, "number": number})
            except Exception as e:  # noqa: BLE001
                out["digital_uaq"] = {"available": False, "error": str(e)[:300]}
        issuer = (fields.get("issuing_authority") or {}).get("value")
        accepted = dt.get("accepted_issuers") or ""
        if issuer:
            options = [x.strip() for x in re.split(r"[;/,()]| or ", accepted) if len(x.strip()) > 2]
            hit, score, opt = fuzzy_in(issuer, options, 0.8) if options else (None, 0.0, None)
            if not hit and options and normalise(issuer) and any(normalise(issuer) in normalise(o) or normalise(o) in normalise(issuer) for o in options):
                hit = True
            out["issuer"] = {"name": issuer, "accepted": hit, "score": score, "matched": opt, "accepted_issuers": accepted}
        else:
            text = st.get("text", "")
            toks = [t for t in re.split(r"[;/,()]| or ", accepted) if len(t.strip()) > 3]
            found = next((t.strip() for t in toks if normalise(t) and normalise(t) in normalise(text[:3000])), None)
            out["issuer"] = {"name": found, "accepted": True if found else None, "accepted_issuers": accepted,
                             "note": "issuer inferred from document header" if found else "issuer not printed / not found"}
        res["verification"] = out
        return AgentResult("ok", f"method {dt.get('verify')}; issuer {out['issuer'].get('accepted')}"
                           + (f"; digital UAQ {out.get('digital_uaq', {}).get('status')}" if "digital_uaq" in out else ""))


@register_agent
class AssembleAgent(Agent):
    name = "assemble"
    title = "Evidence assembly"
    description = "Consolidates findings into the document analysis record (confidence summary, parts check)."

    async def run(self, ctx: AgentContext) -> AgentResult:
        st = ctx.state
        res = R(ctx)
        lib = {d["doc_type_id"]: d for d in st["library"]}
        dt = lib.get(res.get("extraction", {}).get("doc_type_id"), {})
        expected_parts = dt.get("parts", 1)
        n_pages = len(st.get("pages") or [])
        text = st.get("text", "")
        detected = n_pages
        if expected_parts == 2 and n_pages == 1:
            # a single image showing both sides (front + MRZ/back text) counts as complete
            if re.search(r"[A-Z0-9<]{20,}", text) and re.search(r"(name|الاسم)", text, re.I):
                detected = 2
        res["parts"] = {"expected": expected_parts, "detected": detected,
                        "complete": expected_parts in (0, 1) or detected >= expected_parts}
        res["summary"] = {
            "doc_type_id": res.get("extraction", {}).get("doc_type_id"),
            "classification_confidence": res.get("classification", {}).get("confidence"),
            "fields_extracted": sum(1 for v in res.get("extraction", {}).get("fields", {}).values() if v.get("value") not in (None, "", [])),
            "tamper_score": res.get("tamper", {}).get("score"),
            "qr": res.get("qr", {}).get("decoded"),
            "stamp": res.get("stamp", {}).get("present"),
            "signature": res.get("signature", {}).get("present"),
            "legible": res.get("quality", {}).get("legible"),
        }
        return AgentResult("ok", "analysis assembled")


def build_graph() -> AgentGraph:
    return AgentGraph("document_intelligence", [
        Node("intake", FileIntakeAgent()),
        Node("preprocess", PreprocessAgent(), ["intake"]),
        Node("ocr", OCRAgent(), ["preprocess"]),
        Node("classify", ClassificationAgent(), ["ocr"]),
        Node("extract", ExtractionAgent(), ["classify"]),
        Node("qr", QRAgent(), ["preprocess"], optional=True),
        Node("stamp_signature", StampSignatureAgent(), ["preprocess"], optional=True),
        Node("forensics", ForensicsAgent(), ["preprocess"], optional=True),
        Node("verify", VerificationAgent(), ["extract", "qr"], optional=True),
        Node("assemble", AssembleAgent(), ["verify", "stamp_signature", "forensics", "extract"]),
    ], title="Document Intelligence pipeline")


def now() -> float:
    return time.perf_counter()
