"""Document-intelligence engines on the synthetic documents (TC-001..TC-006, TC-026..TC-028)."""
import io
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TD = ROOT / "test-data"
from conftest import svc_import  # noqa: E402

classify = svc_import("document-intelligence", "app.engines.classify")
extract = svc_import("document-intelligence", "app.engines.extract")
files = svc_import("document-intelligence", "app.engines.files")
forensics = svc_import("document-intelligence", "app.engines.forensics")
pages = svc_import("document-intelligence", "app.engines.pages")
vision = svc_import("document-intelligence", "app.engines.vision")
STORE = svc_import("sdf-registry", "app.store")

pytestmark = pytest.mark.skipif(not (TD / "standalone").exists(), reason="run tools/generate_test_data.py first")


def library():
    lib = json.loads((ROOT / "sdf" / "seed" / "doc_types.json").read_text())["items"]
    doc_type_aliases, doc_type_keywords = STORE.doc_type_aliases, STORE.doc_type_keywords
    for d in lib:
        d["keywords"] = doc_type_keywords(d)
        d["aliases"] = doc_type_aliases(d["name_en"], d.get("accepted_issuers", ""))
    return lib


def test_sniff_formats():
    assert files.sniff_format(b"%PDF-1.7 ...") == "PDF"
    assert files.sniff_format(b"\xff\xd8\xff\xe0....") == "JPEG"
    assert files.sniff_format(b"\x89PNG\r\n\x1a\n") == "PNG"
    assert files.sniff_format(b"MZ\x90\x00") == "EXECUTABLE"
    assert files.sniff_format(b"GIF89a", "x.gif") == "GIF"


def test_corrupt_and_encrypted_pdfs_detected():
    assert not files.check_integrity(b"%PDF-1.4 garbage", "PDF")["ok"]
    from pypdf import PdfReader, PdfWriter

    w = PdfWriter()
    w.append(PdfReader(str(TD / "standalone" / "trade_license.pdf")))
    w.encrypt("secret")
    buf = io.BytesIO()
    w.write(buf)
    res = files.check_integrity(buf.getvalue(), "PDF")
    assert not res["ok"] and res["password_protected"]


async def test_eicar_detected_without_clamav():
    eicar = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
    assert (await files.malware_scan(eicar, None))["clean"] is False
    assert (await files.malware_scan(b"%PDF-1.4 hello", None))["clean"] is True


@pytest.mark.parametrize("fname,expected", [("trade_license.pdf", "DT-TL"), ("site_plan.pdf", "DT-SITE-PLAN"),
                                            ("emirates_id.pdf", "DT-EID"), ("mulkiya.pdf", "DT-VEH-OWN")])
def test_classification_of_generated_documents(fname, expected):
    data = (TD / "standalone" / fname).read_bytes()
    pg = pages.render(data, "PDF")
    text = "\n".join(p.text for p in pg)
    res = classify.ensemble(classify.lexical_scores(text, library()), None, None, expected)
    assert res["doc_type_id"] == expected and res["confidence"] >= 0.85


def test_text_layer_extraction_with_boxes():
    data = (TD / "standalone" / "trade_license.pdf").read_bytes()
    pg = pages.render(data, "PDF")
    assert pg[0].text_source == "pdf_text" and pg[0].words
    dt = next(d for d in library() if d["doc_type_id"] == "DT-TL")
    heur = extract.heuristic_extract(pg[0].text, dt["fields"])
    out = extract.merge_extractions(dt["fields"], heur, None, pg, 1.0)
    assert out["license_no"]["value"] == "UAQ-TL-100245"
    assert out["expiry_date"]["value"] == "2027-06-30"
    assert isinstance(out["activities"]["value"], list) and len(out["activities"]["value"]) == 2
    assert out["license_no"]["bbox"] and out["license_no"]["page"] == 1


def test_qr_decoding_on_e_document():
    data = (TD / "standalone" / "trade_license.pdf").read_bytes()
    pg = pages.render(data, "PDF")
    codes = vision.detect_qr(pg[0].image)
    assert codes and codes[0]["decoded"] and "UAQ-TL-100245" in codes[0]["payload"]


def test_stamp_detection():
    pg = pages.render((TD / "standalone" / "site_plan.pdf").read_bytes(), "PDF")
    assert vision.detect_stamps(pg[0].image)


def test_forensics_flags_edited_pdf_but_not_genuine():
    edited = (TD / "documents" / "SRV02-06" / "mulkiya_edited.pdf").read_bytes()
    assert forensics.tamper_assessment(edited, "PDF", pages.render(edited, "PDF"))["score"] >= 0.8
    genuine = (TD / "standalone" / "trade_license.pdf").read_bytes()
    assert forensics.tamper_assessment(genuine, "PDF", pages.render(genuine, "PDF"))["score"] < 0.5


def test_quality_metrics():
    blurred = (TD / "documents" / "SRV02-12" / "mulkiya_blurred.jpg").read_bytes()
    pg = pages.render(blurred, "JPEG")
    q = pages.quality(pg[0])
    assert q["effective_dpi"] < 200 or q["blur_variance"] < 60


def test_language_detection():
    assert pages.detect_language("This is an English trade license document with fields")["language"] == "en"
    assert pages.detect_language("هذه رخصة تجارية صادرة من دائرة التنمية الاقتصادية في أم القيوين")["language"] == "ar"
