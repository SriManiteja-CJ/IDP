"""Synthetic document renderer for test data (no personal data: every person / company is fictitious).

Produces A4 PDFs with a real text layer (like Digital UAQ e-documents) or image-only scans,
with optional QR codes, coloured seals, hand signatures, bilingual titles and forensic
tampering artefacts (editor metadata, incremental updates, pasted regions)."""
from __future__ import annotations

import io
import math
import os
import random
from pathlib import Path

import qrcode
from PIL import Image, ImageDraw, ImageFilter
from reportlab.lib.colors import Color, HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

FONT_CANDIDATES = [os.environ.get("TESTDATA_FONT", ""), "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
                   "/Library/Fonts/Arial Unicode.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
FONT = "Helvetica"
for fp in FONT_CANDIDATES:
    if fp and Path(fp).exists():
        pdfmetrics.registerFont(TTFont("Uni", fp))
        FONT = "Uni"
        break

try:
    import arabic_reshaper
    from bidi.algorithm import get_display

    def ar(s: str) -> str:
        return get_display(arabic_reshaper.reshape(s)) if s else s
except Exception:  # pragma: no cover
    def ar(s: str) -> str:
        return s

NAVY = HexColor("#1E3A6D")
INK = Color(0.08, 0.16, 0.55)


def qr_image(payload: str, box: int = 6) -> Image.Image:
    q = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=box, border=2)
    q.add_data(payload)
    q.make(fit=True)
    return q.make_image(fill_color="black", back_color="white").convert("RGB")


def draw_stamp(c: canvas.Canvas, x: float, y: float, r: float, text: str, color=INK) -> None:
    c.saveState()
    c.setStrokeColor(color)
    c.setFillColor(color)
    c.setLineWidth(2.6)
    c.circle(x, y, r, stroke=1, fill=0)
    c.setLineWidth(1.2)
    c.circle(x, y, r * 0.78, stroke=1, fill=0)
    c.setFont(FONT, 6.5)
    words = text.upper()[:40]
    n = len(words)
    for i, ch in enumerate(words):
        ang = math.pi / 2 + math.pi * 0.9 * (0.5 - i / max(n - 1, 1))
        c.saveState()
        c.translate(x + r * 0.88 * math.cos(ang), y + r * 0.88 * math.sin(ang))
        c.rotate(math.degrees(ang) - 90)
        c.drawCentredString(0, -2, ch)
        c.restoreState()
    c.setFont(FONT, 8)
    c.drawCentredString(x, y + 2, "OFFICIAL")
    c.drawCentredString(x, y - 9, "SEAL")
    c.restoreState()


def draw_signature(c: canvas.Canvas, x: float, y: float, w: float = 170, seed: int = 1) -> None:
    rnd = random.Random(seed)
    c.saveState()
    c.setStrokeColor(INK)
    c.setLineWidth(1.9)
    p = c.beginPath()
    p.moveTo(x, y)
    cx = x
    for i in range(6):
        nx = cx + w / 6
        p.curveTo(cx + rnd.uniform(5, 20), y + rnd.uniform(15, 38), nx - rnd.uniform(5, 20), y - rnd.uniform(10, 30), nx, y + rnd.uniform(-6, 6))
        cx = nx
    c.drawPath(p, stroke=1, fill=0)
    p2 = c.beginPath()
    p2.moveTo(x + 15, y - 12)
    p2.curveTo(x + w * 0.4, y - 22, x + w * 0.7, y - 4, x + w * 0.95, y - 14)
    c.drawPath(p2, stroke=1, fill=0)
    c.restoreState()


def make_pdf(path: Path, *, issuer_en: str, issuer_ar: str = "", title_en: str, title_ar: str = "", fields: list[tuple[str, str]],
             qr_payload: str | None = None, stamp: bool = False, signature: bool = False, e_document: bool = False,
             pages: int = 1, second_page_fields: list[tuple[str, str]] | None = None, producer: str = "UAQ Digital Services",
             mod_date_differs: bool = False, incremental_updates: int = 0, footer: str = "", seed: int = 1,
             mrz: list[str] | None = None) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle(title_en)
    c.setAuthor(issuer_en)
    c.setProducer(producer)
    c.setCreator(producer)
    W, H = A4
    for page in range(pages):
        c.setFillColor(NAVY)
        c.rect(0, H - 70, W, 70, stroke=0, fill=1)
        c.setFillColor(HexColor("#FFFFFF"))
        c.setFont(FONT, 12)
        c.drawString(36, H - 32, issuer_en)
        if issuer_ar:
            c.drawRightString(W - 36, H - 32, ar(issuer_ar))
        c.setFont(FONT, 8)
        c.drawString(36, H - 50, "Government of Umm Al Quwain" if "UAQ" in issuer_en or "Umm Al Quwain" in issuer_en else "United Arab Emirates")
        c.setFillColor(HexColor("#111827"))
        c.setFont(FONT, 17)
        c.drawString(36, H - 108, title_en if page == 0 else f"{title_en} (back)")
        if title_ar:
            c.setFont(FONT, 14)
            c.drawRightString(W - 36, H - 108, ar(title_ar))
        c.setStrokeColor(HexColor("#E5E7EB"))
        c.line(36, H - 120, W - 36, H - 120)
        rows = fields if page == 0 else (second_page_fields or [])
        y = H - 148
        c.setFont(FONT, 11)
        for label, value in rows:
            c.setFillColor(HexColor("#374151"))
            c.drawString(40, y, f"{label}:")
            c.setFillColor(HexColor("#111827"))
            txt = str(value)
            if any("؀" <= ch <= "ۿ" for ch in txt):
                txt = ar(txt)
            c.drawString(215, y, txt[:80])
            y -= 21
            if y < 220:
                break
        if mrz and page == pages - 1:
            c.setFont("Courier", 11)
            yy = 150
            for line in mrz:
                c.drawString(40, yy, line)
                yy -= 15
        if e_document and page == 0:
            c.setFont(FONT, 8.5)
            c.setFillColor(HexColor("#6B7280"))
            c.drawString(40, 120, "This is a certified e-document issued without signature. Kindly scan the QR code to verify.")
        if qr_payload and page == 0:
            img = qr_image(qr_payload)
            c.drawImage(ImageReader(img), W - 150, 70, 110, 110)
        if stamp and page == pages - 1:
            draw_stamp(c, W - 230, 150, 48, issuer_en.split("(")[0][:30])
        if signature and page == pages - 1:
            c.setFont(FONT, 9)
            c.setFillColor(HexColor("#374151"))
            c.drawString(40, 200, "Authorised signatory:")
            draw_signature(c, 50, 160, 170, seed)
        if footer:
            c.setFont(FONT, 7.5)
            c.setFillColor(HexColor("#9CA3AF"))
            c.drawString(36, 40, footer)
        c.showPage()
    c.save()
    data = buf.getvalue()
    if mod_date_differs:
        data = data.replace(b"/ModDate (D:", b"/ModDate (D:2099", 1) if b"/ModDate" in data else data
    if incremental_updates:
        # empty incremental revisions: re-append the trailer (valid PDF, but the file carries edit history)
        tail = data[data.rfind(b"trailer"):] if b"trailer" in data else data[data.rfind(b"startxref"):]
        for _ in range(incremental_updates):
            data += b"\n" + tail
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return data


def pdf_to_scan(pdf_bytes: bytes, path: Path, dpi: int = 220, blur: float = 0.0, noise: float = 4.0, rotate: float = 0.6,
                quality: int = 88, paste_patch: bool = False, downscale: float = 1.0) -> bytes:
    import numpy as np
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(pdf_bytes)
    pages = [pdf[i].render(scale=dpi / 72).to_pil().convert("RGB") for i in range(len(pdf))]
    im = pages[0] if len(pages) == 1 else _stack(pages)
    if rotate:
        im = im.rotate(rotate, expand=False, fillcolor="white")
    if paste_patch:
        # copy-move forgery: clone a textured region (numbers) to another place
        w, h = im.size
        box = (int(w * 0.36), int(h * 0.20), int(w * 0.70), int(h * 0.26))
        patch = im.crop(box)
        im.paste(patch, (int(w * 0.36), int(h * 0.44)))
        im.paste(patch, (int(w * 0.36), int(h * 0.52)))
    if blur:
        im = im.filter(ImageFilter.GaussianBlur(blur))
    if downscale != 1.0:
        im = im.resize((int(im.width * downscale), int(im.height * downscale)))
    if noise:
        a = np.asarray(im).astype(np.int16)
        a = np.clip(a + np.random.default_rng(7).normal(0, noise, a.shape), 0, 255).astype(np.uint8)
        im = Image.fromarray(a)
    out = io.BytesIO()
    eff_dpi = int(dpi * downscale)
    im.save(out, "JPEG", quality=quality, dpi=(eff_dpi, eff_dpi))
    data = out.getvalue()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return data


def _stack(pages: list[Image.Image]) -> Image.Image:
    w = max(p.width for p in pages)
    h = sum(p.height for p in pages)
    out = Image.new("RGB", (w, h), "white")
    y = 0
    for p in pages:
        out.paste(p, (0, y))
        y += p.height
    return out


def make_logo(path: Path, text: str = "Ibdaa", bad: bool = False) -> bytes:
    im = Image.new("RGB", (600, 600), "white")
    d = ImageDraw.Draw(im)
    d.ellipse((80, 80, 520, 520), outline=(30, 58, 109), width=18)
    d.text((220, 280), text, fill=(30, 58, 109))
    if bad:
        d.text((210, 330), "CASINO", fill=(200, 0, 0))
    out = io.BytesIO()
    im.save(out, "PNG", dpi=(300, 300))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(out.getvalue())
    return out.getvalue()
