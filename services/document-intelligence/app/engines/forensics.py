"""C4 image / document forensics (FR-010): error-level analysis, copy-move, PDF metadata and
incremental-update edits, font inconsistency. Produces a tamper score in [0, 1] with signals;
thresholds P16 (reject) / P17 (refer) are applied by the global rules G17 / G18."""
from __future__ import annotations

import io
import re

import numpy as np
from PIL import Image, ImageChops

EDITORS = ("photoshop", "gimp", "paint.net", "pixlr", "canva", "affinity", "illustrator", "inkscape", "ilovepdf edit",
           "pdf editor", "foxit phantompdf", "sejda", "smallpdf edit", "pdfescape", "acrobat pro dc edit")


def ela_score(im: Image.Image, quality: int = 90) -> dict:
    """Error-level analysis: re-save as JPEG and measure how concentrated the residual is.
    Pasted regions recompress differently and show up as localised high-error blocks."""
    src = im.convert("RGB")
    if max(src.size) > 1600:
        src = src.copy()
        src.thumbnail((1600, 1600))
    buf = io.BytesIO()
    src.save(buf, "JPEG", quality=quality)
    re_ = Image.open(io.BytesIO(buf.getvalue()))
    diff = np.asarray(ImageChops.difference(src, re_), dtype=np.float32).max(axis=2)
    h, w = diff.shape
    bs = 32
    blocks = []
    for y in range(0, h - bs + 1, bs):
        for x in range(0, w - bs + 1, bs):
            blocks.append(diff[y : y + bs, x : x + bs].mean())
    if not blocks:
        return {"score": 0.0}
    b = np.array(blocks)
    med = float(np.median(b)) + 1e-3
    p99 = float(np.percentile(b, 99.5))
    outliers = float((b > med * 8 + 6).mean())
    ratio = p99 / med
    # a few strongly deviating blocks = local edit; uniform residual = untouched compression
    score = 0.0
    if ratio > 12 and outliers > 0.002:
        score = min(1.0, 0.25 + (ratio - 12) / 60 + outliers * 6)
    return {"score": round(float(score), 3), "p99_over_median": round(ratio, 2), "outlier_blocks": round(outliers, 4)}


def copy_move_score(im: Image.Image) -> dict:
    """Copy-move (cloning) detection: duplicated textured blocks that share ONE displacement vector.

    Text naturally repeats glyphs at random offsets; a cloned region (pasted stamp, duplicated
    number) produces many duplicate blocks with the same (dy, dx) shift."""
    width = min(im.width, 900)
    g = np.asarray(im.convert("L").resize((width, int(im.height * width / im.width))), dtype=np.int16)
    bs = 24
    h, w = g.shape
    seen: dict[bytes, list[tuple[int, int]]] = {}
    total = 0
    for y in range(0, h - bs + 1, bs // 3):
        for x in range(0, w - bs + 1, bs // 3):
            blk = g[y : y + bs, x : x + bs]
            if blk.std() < 30:  # skip flat / background blocks
                continue
            total += 1
            seen.setdefault((blk // 16).astype(np.int8).tobytes(), []).append((y, x))
    shifts: dict[tuple[int, int], int] = {}
    for locs in seen.values():
        if len(locs) < 2 or len(locs) > 6:  # highly repetitive patterns (rulers, QR modules) are not clones
            continue
        for i in range(len(locs)):
            for j in range(i + 1, len(locs)):
                dy, dx = locs[j][0] - locs[i][0], locs[j][1] - locs[i][1]
                if abs(dy) + abs(dx) < bs * 3:
                    continue
                if abs(dx) < 0.15 * w and abs(dy) > 0.3 * h:
                    continue  # repeated page template (front / back stacked, repeated header) - not a clone
                k = (round(dy / 8), round(dx / 8))
                shifts[k] = shifts.get(k, 0) + 1
    best = max(shifts.values(), default=0)
    # copy-move alone is "possible tampering" (grey band P17..P16 -> REFER); it is capped below P16
    score = 0.0 if best < 12 else min(0.7, 0.5 + (best - 12) / 100)
    return {"score": round(score, 3), "max_shared_shift_blocks": best, "textured_blocks": total}


def pdf_metadata_signals(data: bytes) -> dict:
    sig: dict = {"score": 0.0, "signals": []}
    try:
        from pypdf import PdfReader

        r = PdfReader(io.BytesIO(data), strict=False)
        meta = {k.lstrip("/"): str(v) for k, v in (r.metadata or {}).items()}
    except Exception:  # noqa: BLE001
        return sig
    sig["metadata"] = {k: meta.get(k) for k in ("Producer", "Creator", "CreationDate", "ModDate") if meta.get(k)}
    tool = (meta.get("Producer", "") + " " + meta.get("Creator", "")).lower()
    score = 0.0
    if any(e in tool for e in EDITORS):
        score += 0.45
        sig["signals"].append(f"edited with {tool.strip()[:60]}")
    cd, md = meta.get("CreationDate"), meta.get("ModDate")
    if cd and md and re.sub(r"\D", "", cd)[:12] != re.sub(r"\D", "", md)[:12]:
        score += 0.15
        sig["signals"].append("modified after creation")
    eofs = data.count(b"%%EOF")
    if eofs > 1:
        score += min(0.3, 0.15 * (eofs - 1))
        sig["signals"].append(f"{eofs - 1} incremental update(s)")
    try:
        fonts = set()
        for p in r.pages[:3]:
            res = p.get("/Resources") or {}
            fd = res.get("/Font") or {}
            for f in fd.values():
                fo = f.get_object()
                fonts.add(str(fo.get("/BaseFont", "")).split("+")[-1])
        sig["fonts"] = sorted(fonts)
        if len(fonts) >= 6:
            score += 0.2
            sig["signals"].append(f"{len(fonts)} different fonts (font inconsistency)")
    except Exception:  # noqa: BLE001
        pass
    sig["score"] = round(min(score, 1.0), 3)
    return sig


def tamper_assessment(data: bytes, fmt: str, pages: list) -> dict:
    parts = {}
    if fmt == "PDF":
        parts["pdf_metadata"] = pdf_metadata_signals(data)
    raster = fmt in ("JPEG", "JPG", "PNG", "TIFF") or (fmt == "PDF" and pages and pages[0].text_source != "pdf_text")
    if pages and raster:
        # pixel forensics only make sense for raster content; born-digital PDFs are checked via metadata / revisions
        im = pages[0].image
        if fmt in ("JPEG", "JPG") or fmt == "PDF":
            parts["ela"] = ela_score(im)
        parts["copy_move"] = copy_move_score(im)
    scores = [v.get("score", 0.0) for v in parts.values()]
    # noisy-OR combination of independent detectors
    combined = 1.0
    for s in scores:
        combined *= (1 - s)
    combined = round(1 - combined, 3)
    signals = []
    for k, v in parts.items():
        for s in v.get("signals", []):
            signals.append(f"{k}: {s}")
        if v.get("score", 0) >= 0.3 and k in ("ela", "copy_move"):
            signals.append(f"{k}: score {v['score']}")
    return {"score": combined, "detectors": parts, "signals": signals,
            "method": "ELA + copy-move + PDF metadata/increments + font consistency"}
