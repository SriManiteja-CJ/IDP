"""C4 visual checks: QR / barcode detection and decoding, stamp detection, signature detection.

Classical computer-vision detectors give fast, explainable signals with confidences; the VLM
(when available) confirms ambiguous cases. Detections carry normalised bounding boxes."""
from __future__ import annotations

import numpy as np
from PIL import Image

try:
    import cv2  # type: ignore
except Exception:  # pragma: no cover
    cv2 = None


def _bgr(im: Image.Image):
    return cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR)


def detect_qr(im: Image.Image) -> list[dict]:
    if cv2 is None:
        return []
    img = _bgr(im)
    H, W = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    inv_gray = cv2.bitwise_not(gray)
    _, otsu = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    inv_otsu = cv2.bitwise_not(otsu)
    variants = [img, gray, inv_gray, otsu, inv_otsu]

    out: list[dict] = []
    det = cv2.QRCodeDetector()

    def _add(txt: str | None, pts, scale: float) -> None:
        if pts is None:
            return
        pts_arr = np.asarray(pts, dtype=np.float32).reshape(-1, 2) / scale
        if pts_arr.shape[0] < 4:
            return
        xs, ys = pts_arr[:, 0], pts_arr[:, 1]
        out.append({"type": "QR", "payload": txt or None, "decoded": bool(txt),
                    "bbox": [float(xs.min() / W), float(ys.min() / H), float(xs.max() / W), float(ys.max() / H)]})

    for scale in (1.0, 2.0, 3.0):
        for var in variants:
            src = var if scale == 1.0 else cv2.resize(var, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
            try:
                ok, decoded, points, _ = det.detectAndDecodeMulti(src)
            except Exception:  # noqa: BLE001
                ok, decoded, points = False, [], None
            if ok and points is not None:
                for txt, pts in zip(decoded, points):
                    _add(txt, pts, scale)
            if not any(o["decoded"] for o in out):
                try:
                    txt, pts, _ = det.detectAndDecode(src)
                except Exception:  # noqa: BLE001
                    txt, pts = "", None
                if txt and pts is not None:
                    _add(txt, pts, scale)
            if any(o["decoded"] for o in out):
                break
        if any(o["decoded"] for o in out):
            break
    # dedupe
    uniq, seen = [], set()
    for o in out:
        k = (o["payload"], round(o["bbox"][0], 2), round(o["bbox"][1], 2))
        if k not in seen:
            seen.add(k)
            uniq.append(o)
    return uniq


def _ink_mask(hsv, kind: str):
    if kind == "blue":
        return cv2.inRange(hsv, (95, 60, 40), (140, 255, 255))
    if kind == "red":
        a = cv2.inRange(hsv, (0, 80, 60), (10, 255, 255))
        b = cv2.inRange(hsv, (165, 80, 60), (180, 255, 255))
        return cv2.bitwise_or(a, b)
    if kind == "purple":
        return cv2.inRange(hsv, (125, 50, 40), (160, 255, 255))
    if kind == "green":
        return cv2.inRange(hsv, (40, 60, 40), (85, 255, 255))
    raise ValueError(kind)


def detect_stamps(im: Image.Image) -> list[dict]:
    """Coloured, roughly round / rectangular seals with a ring structure."""
    if cv2 is None:
        return []
    img = _bgr(im)
    H, W = img.shape[:2]
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    found = []
    for color in ("blue", "red", "purple", "green"):
        m = _ink_mask(hsv, color)
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8), iterations=2)
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in cnts:
            x, y, w, h = cv2.boundingRect(c)
            side = min(w, h)
            if side < 0.06 * min(W, H) or side > 0.5 * min(W, H):
                continue
            aspect = w / max(h, 1)
            if not 0.6 <= aspect <= 1.7:
                continue
            area = cv2.contourArea(c)
            peri = cv2.arcLength(c, True) or 1
            circularity = 4 * np.pi * area / (peri * peri)
            roi = m[y : y + h, x : x + w]
            fill = float((roi > 0).mean())
            # seals: outline ring + inner text -> moderate fill; solid blobs (logos) are rejected
            if fill > 0.75 or fill < 0.08:
                continue
            score = 0.45 + 0.3 * min(circularity / 0.7, 1.0) + 0.25 * (1 - abs(fill - 0.3) / 0.7)
            found.append({"color": color, "bbox": [x / W, y / H, (x + w) / W, (y + h) / H],
                          "confidence": round(float(min(score, 0.98)), 3), "circularity": round(float(circularity), 3)})
    found.sort(key=lambda d: -d["confidence"])
    return found[:5]


def detect_signatures(im: Image.Image, stamps: list[dict] | None = None) -> list[dict]:
    """Hand-written ink strokes: thin, curvy, connected components outside stamps and text lines."""
    if cv2 is None:
        return []
    img = _bgr(im)
    H, W = img.shape[:2]
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    blue = _ink_mask(hsv, "blue")
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    dark = cv2.inRange(gray, 0, 90)
    candidates = []
    for name, m in (("blue", blue), ("dark", dark)):
        k = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8), iterations=2)
        cnts, _ = cv2.findContours(k, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in cnts:
            x, y, w, h = cv2.boundingRect(c)
            if w < 0.08 * W or w > 0.6 * W or h < 0.02 * H or h > 0.2 * H:
                continue
            box = [x / W, y / H, (x + w) / W, (y + h) / H]
            if stamps and any(_overlap(box, s["bbox"]) > 0.3 for s in stamps):
                continue
            roi = m[y : y + h, x : x + w]
            ink = float((roi > 0).mean())
            if not 0.02 <= ink <= 0.35:
                continue
            # curvature: count direction changes along skeleton-ish contour
            cs, _ = cv2.findContours(roi, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
            total_len = sum(cv2.arcLength(cc, False) for cc in cs)
            n_comp = len(cs)
            # printed text: many small components; signatures: few long strokes
            stroke_ratio = total_len / max(n_comp, 1) / max(h, 1)
            if stroke_ratio < 1.2 or n_comp > 60:
                continue
            conf = 0.5 + min(stroke_ratio / 12, 0.3) + (0.15 if name == "blue" else 0.0)
            candidates.append({"ink": name, "bbox": box, "confidence": round(float(min(conf, 0.95)), 3),
                               "stroke_ratio": round(float(stroke_ratio), 2)})
    candidates.sort(key=lambda d: -d["confidence"])
    return candidates[:3]


def _overlap(a: list[float], b: list[float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    area = max((a[2] - a[0]) * (a[3] - a[1]), 1e-9)
    return inter / area
