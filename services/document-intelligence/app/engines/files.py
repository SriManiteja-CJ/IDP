"""C0 file intake: format sniffing (magic bytes, not the file name), size, integrity /
password protection, and malware scanning (ClamAV clamd when configured + EICAR check)."""
from __future__ import annotations

import asyncio
import io
import struct
import zipfile

EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


def sniff_format(data: bytes, file_name: str = "") -> str:
    h = data[:16]
    if h.startswith(b"%PDF"):
        return "PDF"
    if h.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if h.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if h[:4] in (b"II*\x00", b"MM\x00*"):
        return "TIFF"
    if h.startswith(b"PK\x03\x04"):
        try:
            names = zipfile.ZipFile(io.BytesIO(data)).namelist()
            if "word/document.xml" in names:
                return "DOCX"
            return "ZIP"
        except zipfile.BadZipFile:
            return "ZIP"
    if h.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "DOC"
    if h[:4] == b"AC10":
        return "DWG"
    if h.startswith(b"MZ") or h.startswith(b"\x7fELF"):
        return "EXECUTABLE"
    ext = file_name.rsplit(".", 1)[-1].upper() if "." in file_name else ""
    return ext or "UNKNOWN"


def normalise_format(fmt: str) -> str:
    return "JPG" if fmt == "JPEG" else fmt


def format_allowed(fmt: str, allowed: list[str]) -> bool:
    allowed_u = {a.upper() for a in allowed}
    if fmt in ("JPEG", "JPG"):
        return bool({"JPG", "JPEG"} & allowed_u)
    return fmt in allowed_u


def check_integrity(data: bytes, fmt: str) -> dict:
    """Returns {"ok": bool, "reason": str|None, "password_protected": bool, "pages": int}."""
    try:
        if fmt == "PDF":
            from pypdf import PdfReader

            r = PdfReader(io.BytesIO(data), strict=False)
            if r.is_encrypted:
                try:
                    if r.decrypt("") == 0:
                        return {"ok": False, "reason": "password-protected PDF", "password_protected": True, "pages": 0}
                except Exception:  # noqa: BLE001
                    return {"ok": False, "reason": "password-protected PDF", "password_protected": True, "pages": 0}
            n = len(r.pages)
            if n == 0:
                return {"ok": False, "reason": "PDF has no pages", "password_protected": False, "pages": 0}
            return {"ok": True, "reason": None, "password_protected": False, "pages": n,
                    "eof_markers": data.count(b"%%EOF")}
        if fmt in ("JPEG", "PNG", "TIFF"):
            from PIL import Image

            im = Image.open(io.BytesIO(data))
            im.verify()
            im = Image.open(io.BytesIO(data))
            im.load()
            frames = getattr(im, "n_frames", 1)
            return {"ok": True, "reason": None, "password_protected": False, "pages": frames}
        if fmt == "DOCX":
            z = zipfile.ZipFile(io.BytesIO(data))
            if z.testzip() is not None:
                return {"ok": False, "reason": "corrupt DOCX", "password_protected": False, "pages": 0}
            return {"ok": True, "reason": None, "password_protected": False, "pages": 1}
        if fmt == "DOC":
            return {"ok": True, "reason": None, "password_protected": False, "pages": 1}
        return {"ok": True, "reason": None, "password_protected": False, "pages": 1}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": f"cannot open file: {type(e).__name__}", "password_protected": False, "pages": 0}


async def clamd_scan(data: bytes, host: str, port: int = 3310, timeout: float = 30.0) -> dict:
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=5)
    try:
        writer.write(b"zINSTREAM\0")
        for i in range(0, len(data), 1 << 16):
            chunk = data[i : i + (1 << 16)]
            writer.write(struct.pack("!L", len(chunk)) + chunk)
        writer.write(struct.pack("!L", 0))
        await writer.drain()
        resp = (await asyncio.wait_for(reader.read(4096), timeout=timeout)).decode(errors="replace").strip("\0\n ")
    finally:
        writer.close()
    infected = resp.endswith("FOUND")
    return {"engine": "clamav", "clean": not infected, "signature": resp.split(":", 1)[-1].replace("FOUND", "").strip() if infected else None,
            "raw": resp}


async def malware_scan(data: bytes, clamd_host: str | None, clamd_port: int = 3310) -> dict:
    if EICAR in data:
        return {"engine": "builtin", "clean": False, "signature": "EICAR-Test-File"}
    if data[:2] == b"MZ" or data[:4] == b"\x7fELF":
        return {"engine": "builtin", "clean": False, "signature": "Executable content"}
    if clamd_host:
        try:
            return await clamd_scan(data, clamd_host, clamd_port)
        except Exception as e:  # noqa: BLE001
            return {"engine": "clamav", "clean": None, "error": f"scanner unavailable: {e}"}
    return {"engine": "builtin", "clean": True, "signature": None, "note": "ClamAV not configured; signature check only"}


def docx_text(data: bytes) -> str:
    import re

    try:
        xml = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return ""
    xml = re.sub(r"</w:p>", "\n", xml)
    return re.sub(r"<[^>]+>", "", xml)
