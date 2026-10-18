"""Page rendering, PDF text layer with word boxes, OCR (Tesseract ara+eng) and image quality.

Coordinates are normalised to [0, 1] relative to the page (x0, y0, x1, y1; origin top-left)
so the dashboard can overlay evidence boxes on any rendered size."""
from __future__ import annotations

import io
import logging
import re
import shutil
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageOps

log = logging.getLogger("docintel.pages")
RENDER_DPI = 150
# PDFium is not thread-safe: every pypdfium2 call is serialised (scale out with more replicas / workers)
import threading

PDFIUM_LOCK = threading.Lock()


@dataclass
class Word:
    text: str
    bbox: list[float]
    conf: float = 1.0


@dataclass
class Page:
    number: int
    image: Image.Image
    width_px: int
    height_px: int
    effective_dpi: float
    words: list[Word] = field(default_factory=list)
    text: str = ""
    text_source: str = "none"   # pdf_text | ocr | docx | none
    ocr_confidence: float | None = None
    quality: dict = field(default_factory=dict)


def _to_rgb(im: Image.Image) -> Image.Image:
    im = ImageOps.exif_transpose(im)
    return im.convert("RGB") if im.mode != "RGB" else im


def render(data: bytes, fmt: str, max_pages: int = 12) -> list[Page]:
    pages: list[Page] = []
    if fmt == "PDF":
        import pypdfium2 as pdfium

        with PDFIUM_LOCK:
            pdf = pdfium.PdfDocument(data)
            try:
                for i in range(min(len(pdf), max_pages)):
                    pg = pdf[i]
                    w_pt, h_pt = pg.get_size()
                    bmp = pg.render(scale=RENDER_DPI / 72)
                    im = _to_rgb(bmp.to_pil()).copy()  # detach from the PDFium buffer before the document is closed
                    words, text = _pdf_words(pg, w_pt, h_pt)
                    dpi = _pdf_effective_dpi(pg, w_pt, text)
                    pages.append(Page(i + 1, im, im.width, im.height, dpi, words, text, "pdf_text" if text.strip() else "none"))
            finally:
                pdf.close()
        return pages
    if fmt in ("JPEG", "JPG", "PNG", "TIFF"):
        src = Image.open(io.BytesIO(data))
        n = getattr(src, "n_frames", 1)
        for i in range(min(n, max_pages)):
            if n > 1:
                src.seek(i)
            im = _to_rgb(src.copy())
            dpi_meta = src.info.get("dpi", (0, 0))[0] or 0
            # effective resolution: assume the document spans the image width (A4 = 8.27in)
            est = im.width / 8.27
            dpi = float(dpi_meta) if dpi_meta and dpi_meta > 50 else est
            if max(im.size) > 2600:
                im.thumbnail((2600, 2600))
            pages.append(Page(i + 1, im, im.width, im.height, round(dpi, 1)))
        return pages
    return pages


def _pdf_effective_dpi(pg, w_pt: float, text: str) -> float:
    """Digital PDFs (text layer) are resolution independent; scanned PDFs use the embedded image size."""
    if text.strip():
        return 300.0
    try:
        import pypdfium2.raw as pdfium_c  # noqa: F401

        best = 0.0
        for obj in pg.get_objects():
            if obj.type == 3:  # FPDF_PAGEOBJ_IMAGE
                l, b, r, t = obj.get_pos()
                wpx, _ = obj.get_size() if hasattr(obj, "get_size") else (0, 0)
                width_in = max((r - l) / 72.0, 1e-3)
                try:
                    meta = obj.get_metadata()
                    wpx = meta.width
                except Exception:  # noqa: BLE001
                    pass
                if wpx:
                    best = max(best, wpx / width_in)
        return round(best, 1) if best else 150.0
    except Exception:  # noqa: BLE001
        return 150.0


def _pdf_words(pg, w_pt: float, h_pt: float, max_chars: int = 30000) -> tuple[list[Word], str]:
    tp = pg.get_textpage()
    n = min(tp.count_chars(), max_chars)
    if n <= 0:
        return [], ""
    text = tp.get_text_range(0, n)
    words: list[Word] = []
    cur, box = [], None
    for i in range(n):
        ch = tp.get_text_range(i, 1)
        if not ch or ch.isspace():
            if cur:
                words.append(Word("".join(cur), box))
            cur, box = [], None
            continue
        l, b, r, t = tp.get_charbox(i)
        nb = [l / w_pt, 1 - t / h_pt, r / w_pt, 1 - b / h_pt]
        if box is None:
            box = nb
        else:
            box = [min(box[0], nb[0]), min(box[1], nb[1]), max(box[2], nb[2]), max(box[3], nb[3])]
        cur.append(ch)
    if cur:
        words.append(Word("".join(cur), box))
    return words, text


_TESS_LANGS: str | None = None


def tesseract_langs() -> str:
    global _TESS_LANGS
    if _TESS_LANGS is None:
        try:
            import pytesseract

            avail = set(pytesseract.get_languages(config=""))
            _TESS_LANGS = "+".join(l for l in ("ara", "eng") if l in avail) or "eng"
        except Exception:  # noqa: BLE001
            _TESS_LANGS = "eng"
    return _TESS_LANGS


def ocr_available() -> bool:
    return shutil.which("tesseract") is not None


def ocr_page(p: Page) -> None:
    """Tesseract OCR with word boxes and confidences (FR-003 / FR-004)."""
    import pytesseract

    im = p.image
    if im.width < 1400:
        scale = 1400 / im.width
        im = im.resize((int(im.width * scale), int(im.height * scale)))
    gray = ImageOps.grayscale(im)
    d = pytesseract.image_to_data(gray, lang=tesseract_langs(), output_type=pytesseract.Output.DICT, config="--psm 3")
    W, H = gray.size
    words, confs, lines = [], [], {}
    for i, t in enumerate(d["text"]):
        t = (t or "").strip()
        c = float(d["conf"][i]) if str(d["conf"][i]) not in ("-1", "") else -1
        if not t or c < 0:
            continue
        x, y, w, h = d["left"][i], d["top"][i], d["width"][i], d["height"][i]
        words.append(Word(t, [x / W, y / H, (x + w) / W, (y + h) / H], c / 100))
        confs.append(c / 100)
        key = (d["block_num"][i], d["par_num"][i], d["line_num"][i])
        lines.setdefault(key, []).append(t)
    p.words = words
    p.text = "\n".join(" ".join(v) for v in lines.values())
    p.text_source = "ocr"
    p.ocr_confidence = round(float(np.mean(confs)), 3) if confs else 0.0


def quality(p: Page) -> dict:
    """Blur (variance of Laplacian), glare (saturated share), contrast and effective DPI (G10)."""
    g = np.asarray(ImageOps.grayscale(p.image), dtype=np.float32)
    if g.size == 0:
        return {"ok": False}
    lap = (-4 * g[1:-1, 1:-1] + g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:])
    blur_var = float(lap.var())
    glare = float((g > 250).mean())
    dark = float((g < 30).mean())
    contrast = float(g.std())
    q = {"blur_variance": round(blur_var, 1), "glare_ratio": round(glare, 4), "dark_ratio": round(dark, 4),
         "contrast": round(contrast, 1), "effective_dpi": p.effective_dpi}
    p.quality = q
    return q


AR_RX = re.compile(r"[؀-ۿ]")
LAT_RX = re.compile(r"[A-Za-z]")


def detect_language(text: str) -> dict:
    ar = len(AR_RX.findall(text))
    en = len(LAT_RX.findall(text))
    tot = ar + en
    if tot < 20:
        return {"language": "unknown", "arabic_ratio": None, "chars": tot}
    r = ar / tot
    lang = "ar" if r > 0.7 else "en" if r < 0.3 else "mixed"
    return {"language": lang, "arabic_ratio": round(r, 3), "chars": tot}


def page_png(p: Page, max_side: int = 1400) -> bytes:
    im = p.image.copy()
    im.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def page_jpeg(p: Page, max_side: int = 1280, quality_: int = 80) -> bytes:
    im = p.image.copy()
    im.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality_)
    return buf.getvalue()
