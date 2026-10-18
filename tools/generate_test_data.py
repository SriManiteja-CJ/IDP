#!/usr/bin/env python3
"""Generate the IDP test data set: synthetic documents, UAQ register fixtures and test cases.

    python tools/generate_test_data.py            -> test-data/{documents,applications,registers.json,manifest.json}

Everything is fictitious (people, companies, numbers). Each test case is an application
payload (BRD 10.2) with its attachments and the expected engine outcome; tests/e2e replays
them against the running stack.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "libs" / "idp-common"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from idp_common.validators import eid_with_check_digit  # noqa: E402
from testdata.render import make_logo, make_pdf, pdf_to_scan  # noqa: E402

OUT = ROOT / "test-data"
DOCS = OUT / "documents"
SUBMISSION = dt.datetime(2026, 10, 15, 10, 0, tzinfo=dt.timezone(dt.timedelta(hours=4)))
D = lambda y, m, d: dt.date(y, m, d).isoformat()  # noqa: E731
VERIFY = "https://verify.digital.uaq.gov.ae/v"

# --------------------------------------------------------------------------- personas (fictitious)
P = {
    "mohammed": {"name_en": "Mohammed Ali Al Mansoori", "name_ar": "محمد علي المنصوري", "eid": eid_with_check_digit("78419851234567"),
                 "dob": D(1985, 4, 12), "nationality": "UAE", "mobile": "0501234567"},
    "fatima": {"name_en": "Fatima Hassan Al Shamsi", "name_ar": "فاطمة حسن الشامسي", "eid": eid_with_check_digit("78420072345678"),
               "dob": D(2007, 2, 3), "nationality": "UAE", "mobile": "0502345678"},
    "ahmed": {"name_en": "Ahmed Yousef Khan", "name_ar": "أحمد يوسف خان", "eid": eid_with_check_digit("78419903456789"),
              "dob": D(1990, 9, 21), "nationality": "Pakistan", "passport": "PK7781234", "mobile": "0553456789"},
    "khalid": {"name_en": "Khalid Saeed Al Ketbi", "name_ar": "خالد سعيد الكتبي", "eid": eid_with_check_digit("78419784567890"),
               "dob": D(1978, 1, 30), "nationality": "UAE", "mobile": "0564567890"},
    "omar": {"name_en": "Omar Rashid Al Nuaimi", "name_ar": "عمر راشد النعيمي", "eid": eid_with_check_digit("78419885678901"),
             "dob": D(1988, 6, 14), "nationality": "UAE", "passport": "A08812345", "mobile": "0505678901"},
    "sara": {"name_en": "Sara Ibrahim Al Hosani", "name_ar": "سارة إبراهيم الحوسني", "eid": eid_with_check_digit("78419956789012"),
             "dob": D(1995, 11, 2), "nationality": "Jordan", "mobile": "0526789012"},
    "rashed": {"name_en": "Rashed Obaid Al Mazrouei", "name_ar": "راشد عبيد المزروعي", "eid": eid_with_check_digit("78419807890123"),
               "dob": D(1980, 3, 8), "nationality": "UAE", "mobile": "0507890123"},
}
E = {
    "noor": {"name": "Al Noor Transport LLC", "name_ar": "النور للنقل ذ.م.م", "tl": "UAQ-TL-100245", "signatory": "khalid",
             "activities": "Goods transport by heavy trucks; Truck rental", "legal": "Limited Liability Company"},
    "sands": {"name": "Golden Sands Events LLC", "name_ar": "الرمال الذهبية لتنظيم الفعاليات", "tl": "UAQ-TL-200871", "signatory": "omar",
              "activities": "Event organisation; Entertainment events", "legal": "Limited Liability Company"},
    "coastal": {"name": "Coastal Interlock & Landscaping Est.", "name_ar": "مؤسسة الساحل للإنترلوك", "tl": "UAQ-TL-300512",
                "signatory": "rashed", "activities": "Interlock & paving works; Landscaping", "legal": "Sole Establishment"},
    "binrashid": {"name": "Bin Rashid Demolition Contracting", "name_ar": "بن راشد لمقاولات الهدم", "tl": "UAQ-TL-300777",
                  "signatory": "rashed", "activities": "Demolition contracting; Building demolition", "legal": "Sole Establishment"},
    "bayan": {"name": "Al Bayan Engineering Consultants", "name_ar": "البيان للاستشارات الهندسية", "tl": "UAQ-TL-400130",
              "signatory": "khalid", "activities": "Engineering consultancy; Architectural consultancy", "legal": "Limited Liability Company"},
    "breeze": {"name": "Sea Breeze Water Supply Est.", "name_ar": "نسيم البحر لتوريد المياه", "tl": "UAQ-TL-500611", "signatory": "khalid",
               "activities": "Water transport by tankers", "legal": "Sole Establishment"},
    "waha": {"name": "Al Waha Building Contracting LLC", "name_ar": "الواحة لمقاولات البناء ذ.م.م", "tl": "UAQ-TL-300940", "signatory": "rashed",
             "activities": "Building contracting; Decoration works; Swimming-pool construction",
             "legal": "Limited Liability Company"},
}

REG: dict = {"registers": {k: {} for k in ("permits", "land", "contractors", "consultants", "fines", "health_cards", "licences",
                                           "trade_names", "ibdaa_activities", "engineers", "deposits")}, "documents": {}}


def reg_documents(number: str, doc_type: str, data: bytes | None, profile: dict, status: str = "active", **extra) -> None:
    """Anchor an issued document on the (simulated) Digital UAQ blockchain: every genuine copy's hash is recorded."""
    prev = REG["documents"].get(number, {})
    hashes = list(prev.get("sha256_list", []))
    if data:
        hashes.append(hashlib.sha256(data).hexdigest())
    REG["documents"][number] = {"doc_type_id": doc_type, "status": status, "profile": profile, "sha256_list": hashes,
                                "anchor": "0x" + hashlib.sha256(number.encode()).hexdigest()[:40], **extra}


# --------------------------------------------------------------------------- document builders
def doc_eid(path: Path, who: str, *, expiry=D(2029, 5, 1), name=None, eid=None, one_side=False, **kw):
    p = P[who]
    front = [("Name", name or p["name_en"]), ("Name (Arabic)", p["name_ar"]), ("ID Number", eid or p["eid"]),
             ("Nationality", p["nationality"]), ("Date of Birth", p["dob"]), ("Expiry Date", expiry), ("Card Number", "1" + p["eid"][-8:])]
    back = [("Card Number", "1" + p["eid"][-8:]), ("Occupation", "Employee"), ("Issuing Authority", "ICP")]
    mrz = ["ILARE" + (eid or p["eid"]).replace("-", "") + "<<<<<<<<<", p["dob"].replace("-", "")[2:] + "8M2905014ARE<<<<<<<<<<<6",
           (name or p["name_en"]).upper().replace(" ", "<")[:30].ljust(30, "<")]
    return make_pdf(path, issuer_en="Federal Authority for Identity, Citizenship, Customs & Port Security (ICP)", issuer_ar="الهيئة الاتحادية للهوية والجنسية",
                    title_en="Emirates ID Card", title_ar="بطاقة الهوية الإماراتية", fields=front, pages=1 if one_side else 2,
                    second_page_fields=back, mrz=None if one_side else mrz, producer="ICP Smart Services", **kw)


def doc_passport(path: Path, who: str, *, expiry=D(2031, 1, 10), **kw):
    p = P[who]
    given, surname = p["name_en"].split(" ", 1)[0], p["name_en"].split(" ", 1)[1]
    no = p.get("passport", "X0000000")
    mrz = [f"P<{'ARE' if p['nationality'] == 'UAE' else 'PAK'}{surname.upper().replace(' ', '<')}<<{given.upper()}".ljust(44, "<")[:44],
           f"{no}<0{'ARE' if p['nationality'] == 'UAE' else 'PAK'}{p['dob'].replace('-', '')[2:]}0M{expiry.replace('-', '')[2:]}0<<<<<<<<<<<<<<00"]
    return make_pdf(path, issuer_en="Ministry of Interior - Passport Office", title_en="Passport", title_ar="جواز السفر",
                    fields=[("Passport No", no), ("Surname", surname), ("Given Names", given), ("Nationality", p["nationality"]),
                            ("Date of Birth", p["dob"]), ("Expiry Date", expiry), ("Issuing Authority", "Issuing country")],
                    mrz=mrz, **kw)


def doc_mulkiya(path: Path, *, plate, owner_name, owner_id, vehicle_type="Heavy Truck", expiry=D(2027, 3, 31), qr=True, **kw):
    number = plate.replace(" ", "-")
    data = make_pdf(path, issuer_en="UAE Ministry of Interior - Traffic & Licensing", issuer_ar="وزارة الداخلية - المرور والترخيص",
                    title_en="Vehicle Ownership (Mulkiya)", title_ar="ملكية المركبة",
                    fields=[("Plate No", plate), ("Emirate", "Umm Al Quwain"), ("Owner Name", owner_name), ("Owner ID or TL", owner_id),
                            ("Vehicle Type", vehicle_type), ("Chassis No", "JHDFM8JLX" + number[-5:].replace("-", "")),
                            ("Expiry Date", expiry), ("Insurance Expiry", expiry), ("Issuing Authority", "UAE traffic & licensing authority (MOI)")],
                    pages=2, second_page_fields=[("Plate No", plate), ("Model Year", "2021"), ("Colour", "White")],
                    qr_payload=f"https://verify.moi.gov.ae/v/DT-VEH-OWN/{number}" if qr else None, **kw)
    reg_documents(number, "DT-VEH-OWN", data, {"plate_no": plate, "owner_name": owner_name}, issuer="MOI")
    return data


def doc_tl(path: Path, est: str, *, expiry=D(2027, 6, 30), status="active", register=True, name=None, **kw):
    e = E[est]
    members = f"{P[e['signatory']]['name_en']} (Owner)"
    data = make_pdf(path, issuer_en="UAQ Department of Economic Development", issuer_ar="دائرة التنمية الاقتصادية - أم القيوين",
                    title_en="Trade License", title_ar="الرخصة التجارية",
                    fields=[("License No", e["tl"]), ("Trade Name", name or e["name"]), ("Trade Name (Arabic)", e["name_ar"]),
                            ("Legal Type", e["legal"]), ("Issue Date", D(2025, 6, 30)), ("Expiry Date", expiry), ("Members", members),
                            ("Activities", e["activities"]), ("Issuing Authority", "UAQ DED"), ("License Type", "Commercial")],
                    qr_payload=f"{VERIFY}/DT-TL/{e['tl']}", e_document=True, **kw)
    if register:
        reg_documents(e["tl"], "DT-TL", data, {"license_no": e["tl"], "trade_name_en": e["name"]}, status=status,
                      document_date=D(2025, 6, 30), expiry_date=expiry, issuer="UAQ DED")
    return data


def doc_site_plan(path: Path, *, parcel, plot, owner, land_use="Residential", issue=D(2026, 3, 2), stamp=True, **kw):
    data = make_pdf(path, issuer_en="UAQ Urban Planning Department", issuer_ar="دائرة التخطيط العمراني - أم القيوين",
                    title_en="Site Plan", title_ar="خارطة الأرض",
                    fields=[("Parcel ID", parcel), ("Plot No", plot), ("Sector No", "22"), ("Sector Name", "Al Salamah"), ("Area No", "410"),
                            ("Area Name", "Al Salamah"), ("Owner Name", owner), ("Land Use", land_use), ("Land Type", "Freehold"),
                            ("Total Area m2", "1250"), ("Setbacks", "Front 3 m; Sides 1.5 m"), ("Issue Date", issue),
                            ("Plot Dimensions", "25 x 50 m"), ("Issuing Authority", "UAQ Urban Planning Department")],
                    qr_payload=f"{VERIFY}/DT-SITE-PLAN/SP-{parcel}", stamp=stamp, **kw)
    reg_documents(f"SP-{parcel}", "DT-SITE-PLAN", data, {"parcel_id": parcel}, issuer="UAQ Urban Planning Department")
    return data


def doc_letter(path: Path, *, issuer, title, fields, stamp=True, signature=True, seed=3, **kw):
    return make_pdf(path, issuer_en=issuer, title_en=title, fields=fields, stamp=stamp, signature=signature, seed=seed, **kw)


def doc_noc(path: Path, *, issuer, title, number, plot, decision="No objection", issue=D(2026, 9, 1), dtype="DT-NOC-CD", extra=(), **kw):
    data = make_pdf(path, issuer_en=issuer, title_en=title, fields=[("NOC No", number), ("Plot No", plot), ("Project or Plot", f"Plot {plot}"),
                                                                    ("Issue Date", issue), ("Decision", decision), *extra,
                                                                    ("Issuing Authority", issuer)],
                    qr_payload=f"{VERIFY}/{dtype}/{number}", stamp=True, signature=True, seed=7, **kw)
    reg_documents(number, dtype, data, {"noc_no": number}, issuer=issuer)
    return data


# --------------------------------------------------------------------------- cases
CASES: list[dict] = []


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def case(cid: str, title: str, service: str, applicant: dict, app_data: dict, files: list[tuple], expect: dict, tags: list[str],
         notes: str = "", callback: bool = False) -> None:
    atts = []
    for i, (slot, fname, mime, data) in enumerate(files, 1):
        atts.append({"attachment_id": f"{cid}-A{i}", "slot_role": slot, "file_name": fname, "mime_type": mime,
                     "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "file": f"documents/{cid}/{fname}"})
    CASES.append({"case_id": cid, "title": title, "service_id": service, "tags": tags, "notes": notes, "expect": expect,
                  "application": {"request_id": f"DUAQ-{cid}", "service_id": service, "submission_date": SUBMISSION.isoformat(),
                                  "channel": "portal", "applicant": applicant, "application_data": app_data, "attachments": atts,
                                  **({"callback_url": "http://localhost:8006/v1/webhooks/digital-uaq"} if callback else {})}})


def indiv(who: str, **extra) -> dict:
    p = P[who]
    return {"type": "Individual", "emirates_id": p["eid"], "name_en": p["name_en"], "name_ar": p["name_ar"],
            "date_of_birth": p["dob"], "nationality": p["nationality"], "mobile": p["mobile"], **extra}


def estab(est: str) -> dict:
    e = E[est]
    p = P[e["signatory"]]
    return {"type": "Establishment", "emirates_id": p["eid"], "name_en": p["name_en"], "name_ar": p["name_ar"],
            "trade_license_no": e["tl"], "establishment_name": e["name"], "nationality": p["nationality"], "mobile": p["mobile"]}


def d(cid: str) -> Path:
    return DOCS / cid


def build_srv02() -> None:
    k = E["noor"]
    ap = estab("noor")
    base = {"vehicle_plate": "UAQ 41235", "parking_area": 2, "reservation_period": "6 months"}

    def mulk(cid, **kw):
        a = dict(plate="UAQ 41235", owner_name=k["name"], owner_id=k["tl"])
        a.update(kw)
        return doc_mulkiya(d(cid) / "mulkiya.pdf", **a)

    case("SRV02-01", "Truck parking - all checks pass", "SRV_02", ap, base,
         [("VEHICLE_OWNERSHIP", "mulkiya.pdf", "application/pdf", mulk("SRV02-01"))],
         {"decision": "APPROVE", "decision_mode": "recommended", "pass": ["SRV_02-R01", "SRV_02-R02", "SRV_02-R03", "G13", "G21"]},
         ["TC-007", "TC-016", "TC-031", "FR-013"], callback=True)
    case("SRV02-02", "Vehicle type not a truck -> REJECT recommended", "SRV_02", ap, {**base, "vehicle_plate": "UAQ 41236"},
         [("VEHICLE_OWNERSHIP", "mulkiya.pdf", "application/pdf", mulk("SRV02-02", plate="UAQ 41236", vehicle_type="Saloon car"))],
         {"decision": "REJECT", "decision_mode": "recommended", "fail": ["SRV_02-R01"]}, ["TC-007", "TC-031", "TC-022"])
    case("SRV02-03", "Plate differs from application -> RETURN", "SRV_02", ap, {**base, "vehicle_plate": "UAQ 99999"},
         [("VEHICLE_OWNERSHIP", "mulkiya.pdf", "application/pdf", mulk("SRV02-03", plate="UAQ 41237"))],
         {"decision": "RETURN", "fail": ["SRV_02-R03", "G29"]}, ["TC-030", "TC-009", "TC-033"])
    case("SRV02-04", "Expired Mulkiya -> RETURN (G21)", "SRV_02", ap, {**base, "vehicle_plate": "UAQ 41238"},
         [("VEHICLE_OWNERSHIP", "mulkiya.pdf", "application/pdf", mulk("SRV02-04", plate="UAQ 41238", expiry=D(2026, 8, 1)))],
         {"decision": "RETURN", "fail": ["G21"]}, ["TC-029", "TC-033"])
    case("SRV02-05", "Mandatory document missing -> RETURN (G05)", "SRV_02", ap, base, [],
         {"decision": "RETURN", "fail": ["G05"]}, ["TC-001", "TC-009"])
    data = make_pdf(d("SRV02-06") / "mulkiya_edited.pdf", issuer_en="UAE Ministry of Interior - Traffic & Licensing", title_en="Vehicle Ownership (Mulkiya)",
                    fields=[("Plate No", "UAQ 41239"), ("Emirate", "Umm Al Quwain"), ("Owner Name", k["name"]), ("Owner ID or TL", k["tl"]),
                            ("Vehicle Type", "Heavy Truck"), ("Chassis No", "JHDFM8JLX41239"), ("Expiry Date", D(2027, 3, 31)),
                            ("Issuing Authority", "UAE traffic & licensing authority (MOI)")],
                    pages=2, second_page_fields=[("Plate No", "UAQ 41239")], producer="Adobe Photoshop 25.0 (Windows)",
                    mod_date_differs=True, incremental_updates=2)
    case("SRV02-06", "Edited PDF (editor metadata, incremental updates) -> REJECT recommended (G17)", "SRV_02", ap, {**base, "vehicle_plate": "UAQ 41239"},
         [("VEHICLE_OWNERSHIP", "mulkiya_edited.pdf", "application/pdf", data)], {"decision": "REJECT", "fail": ["G17"]}, ["TC-028"])
    tl = doc_tl(d("SRV02-07") / "trade_license.pdf", "noor")
    case("SRV02-07", "Wrong document in slot (trade licence instead of Mulkiya) -> RETURN (G08)", "SRV_02", ap, base,
         [("VEHICLE_OWNERSHIP", "trade_license.pdf", "application/pdf", tl)], {"decision": "RETURN", "fail": ["G08"]}, ["TC-004", "TC-005"])
    (d("SRV02-08")).mkdir(parents=True, exist_ok=True)
    gif = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x00\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
    (d("SRV02-08") / "mulkiya.gif").write_bytes(gif)
    case("SRV02-08", "Unsupported file format -> RETURN (G01)", "SRV_02", ap, base, [("VEHICLE_OWNERSHIP", "mulkiya.gif", "image/gif", gif)],
         {"decision": "RETURN", "fail": ["G01"]}, ["TC-001"])
    eicar = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
    (d("SRV02-09")).mkdir(parents=True, exist_ok=True)
    (d("SRV02-09") / "mulkiya.pdf").write_bytes(b"%PDF-1.4\n" + eicar)
    case("SRV02-09", "Malware (EICAR test signature) -> REFER (G03)", "SRV_02", ap, base,
         [("VEHICLE_OWNERSHIP", "mulkiya.pdf", "application/pdf", b"%PDF-1.4\n" + eicar)], {"decision": "REFER", "fail": ["G03"]}, ["TC-001", "TC-018"])
    case("SRV02-10", "Owner name in grey band -> REFER (UNCERTAIN)", "SRV_02", ap, {**base, "vehicle_plate": "UAQ 41240"},
         [("VEHICLE_OWNERSHIP", "mulkiya.pdf", "application/pdf", mulk("SRV02-10", plate="UAQ 41240", owner_name="Al Nour Trucking Transport", owner_id="TL-UNKNOWN"))],
         {"decision": "REFER", "uncertain": ["SRV_02-R02"]}, ["TC-030", "TC-022"])
    pdf = mulk("SRV02-11", plate="UAQ 41241")
    scan = pdf_to_scan(pdf, d("SRV02-11") / "mulkiya_scan.jpg", dpi=220)
    (d("SRV02-11") / "mulkiya.pdf").unlink()
    case("SRV02-11", "Scanned image (OCR path)", "SRV_02", ap, {**base, "vehicle_plate": "UAQ 41241"},
         [("VEHICLE_OWNERSHIP", "mulkiya_scan.jpg", "image/jpeg", scan)], {"decision": "ANY", "pass": ["G01", "G04", "G10"]},
         ["TC-002", "TC-003"], notes="Exercises Tesseract OCR; exact outcome depends on OCR quality (REFER on low confidence is correct behaviour).")
    pdf = mulk("SRV02-12", plate="UAQ 41242")
    blur = pdf_to_scan(pdf, d("SRV02-12") / "mulkiya_blurred.jpg", dpi=110, blur=3.2, downscale=0.7)
    (d("SRV02-12") / "mulkiya.pdf").unlink()
    case("SRV02-12", "Blurred low-resolution photo -> RETURN (G10)", "SRV_02", ap, {**base, "vehicle_plate": "UAQ 41242"},
         [("VEHICLE_OWNERSHIP", "mulkiya_blurred.jpg", "image/jpeg", blur)], {"decision": "ANY", "fail": ["G10"]}, ["TC-003"])
    case("SRV02-15", "Truck parking - original submission of a document later reused (see SRV02-14)", "SRV_02", ap,
         {**base, "vehicle_plate": "UAQ 41290"},
         [("VEHICLE_OWNERSHIP", "mulkiya.pdf", "application/pdf", mulk("SRV02-15", plate="UAQ 41290"))],
         {"decision": "APPROVE", "decision_mode": "recommended"}, ["TC-028"])
    pdf2 = mulk("SRV02-13", plate="UAQ 41235")
    case("SRV02-13", "Same request_id resubmitted -> idempotent", "SRV_02", ap, base,
         [("VEHICLE_OWNERSHIP", "mulkiya.pdf", "application/pdf", pdf2)], {"decision": "ANY", "idempotency_of": "SRV02-01"}, ["TC-013"],
         notes="Submitted twice by the e2e test with the same request_id; second call must return the first application.")


def build_ed01() -> None:
    m = P["mohammed"]
    REG["registers"]["permits"]["BP-2025-001234"] = {"permit_no": "BP-2025-001234", "status": "active", "parcel_id": "410-22-0087",
                                                     "owner_eid": m["eid"], "plot_no": "87"}
    REG["registers"]["permits"]["BP-2024-000999"] = {"permit_no": "BP-2024-000999", "status": "cancelled", "parcel_id": "410-22-0087"}
    REG["registers"]["land"]["410-22-0087"] = {"parcel_id": "410-22-0087", "owner_eid": m["eid"], "owner_name": m["name_en"]}
    REG["registers"]["fines"][m["eid"]] = {"unpaid_amount_aed": 0, "count": 0}
    REG["registers"]["fines"][P["rashed"]["eid"]] = {"unpaid_amount_aed": 1500, "count": 2}
    base = {"building_permit_no": "BP-2025-001234", "parcel_id": "410-22-0087"}

    def files(cid, who="mohammed", owner=None, issue=D(2026, 3, 2), **eid_kw):
        e = doc_eid(d(cid) / "emirates_id.pdf", who, **eid_kw)
        s = doc_site_plan(d(cid) / "site_plan.pdf", parcel="410-22-0087", plot="87", owner=owner or P["mohammed"]["name_en"], issue=issue)
        return [("APPLICANT_EID", "emirates_id.pdf", "application/pdf", e), ("SITE_PLAN", "site_plan.pdf", "application/pdf", s)]

    case("ED01-01", "Engineering drawings copy - STP approve (Full AI)", "ED01", indiv("mohammed"), base, files("ED01-01"),
         {"decision": "APPROVE", "decision_mode": "auto", "pass": ["ED01-R01", "ED01-R02", "ED01-R03", "G25", "G31", "G15"]},
         ["TC-031", "TC-013", "TC-030", "FR-016"], callback=True)
    case("ED01-02", "Cancelled building permit -> RETURN (R01)", "ED01", indiv("mohammed"), {**base, "building_permit_no": "BP-2024-000999"},
         files("ED01-02"), {"decision": "RETURN", "decision_mode": "auto", "fail": ["ED01-R01"]}, ["TC-007"])
    case("ED01-03", "Applicant is not the plot owner -> REJECT recommended (R02)", "ED01", indiv("ahmed"), base,
         files("ED01-03", who="ahmed"), {"decision": "REJECT", "decision_mode": "recommended", "fail": ["ED01-R02"]}, ["TC-022", "TC-031"])
    case("ED01-04", "Unpaid municipality fines -> RETURN (G31)", "ED01", indiv("rashed"), base,
         files("ED01-04", who="rashed", owner=P["rashed"]["name_en"]), {"decision": "ANY", "fail": ["G31"]}, ["TC-007"])
    case("ED01-05", "Site plan older than 365 days -> RETURN (G23)", "ED01", indiv("mohammed"), base, files("ED01-05", issue=D(2025, 6, 1)),
         {"decision": "RETURN", "fail": ["G23"]}, ["TC-029"])
    case("ED01-06", "Emirates ID number differs from applicant -> RETURN (G25)", "ED01", indiv("mohammed"), base,
         files("ED01-06", eid=eid_with_check_digit("78419859999999")), {"decision": "RETURN", "fail": ["G25"]}, ["TC-030"])
    case("ED01-07", "Emirates ID front only -> RETURN (G07)", "ED01", indiv("mohammed"), base, files("ED01-07", one_side=True),
         {"decision": "RETURN", "fail": ["G07"]}, ["TC-001"])
    s = doc_site_plan(d("ED01-08") / "site_plan.pdf", parcel="410-22-0087", plot="87", owner=P["mohammed"]["name_en"], stamp=False)
    e = doc_eid(d("ED01-08") / "emirates_id.pdf", "mohammed")
    case("ED01-08", "Site plan without authorised stamp -> RETURN (G15)", "ED01", indiv("mohammed"), base,
         [("APPLICANT_EID", "emirates_id.pdf", "application/pdf", e), ("SITE_PLAN", "site_plan.pdf", "application/pdf", s)],
         {"decision": "RETURN", "fail": ["G15"]}, ["TC-027"])
    e = doc_eid(d("ED01-09") / "emirates_id.pdf", "mohammed")
    s = doc_site_plan(d("ED01-09") / "site_plan.pdf", parcel="410-22-0087", plot="87", owner=P["mohammed"]["name_en"])
    case("ED01-09", "Documents uploaded in swapped slots -> re-mapped, APPROVE", "ED01", indiv("mohammed"), base,
         [("SITE_PLAN", "emirates_id.pdf", "application/pdf", e), ("APPLICANT_EID", "site_plan.pdf", "application/pdf", s)],
         {"decision": "APPROVE", "pass": ["G08", "G05"]}, ["TC-004", "FR-005"])
    case("ED01-10", "Missing mandatory application field -> RETURN (G32)", "ED01", indiv("mohammed"), {"parcel_id": "410-22-0087"},
         files("ED01-10"), {"decision": "RETURN", "fail": ["G32"]}, ["TC-013"])


def build_srv19() -> None:
    k = E["breeze"]
    ap = estab("breeze")
    base = {"vehicle_plate": "UAQ 77120", "request_type": "issue", "tank_capacity_gallons": 5000, "existing_permit_no": "N/A"}

    def files(cid, cap=5000, vtype="Water Tanker", plate="UAQ 77120"):
        m = doc_mulkiya(d(cid) / "mulkiya.pdf", plate=plate, owner_name=k["name"], owner_id=k["tl"], vehicle_type=vtype)
        t = doc_letter(d(cid) / "tank_letter.pdf", issuer="Emirates Tank Industries (licensed workshop)", title="Vehicle Tank Capacity Letter",
                       fields=[("Vehicle Plate", plate), ("Tank Capacity Gallons", str(cap)), ("Date", D(2026, 9, 20)),
                               ("Chassis No", "JHDFM8JLX77120"), ("Issuing Authority", "Tank manufacturer / licensed workshop")])
        return [("TANK_CAPACITY_LETTER", "tank_letter.pdf", "application/pdf", t), ("VEHICLE_OWNERSHIP", "mulkiya.pdf", "application/pdf", m)]

    case("SRV19-01", "Water transfer permit - STP approve", "SRV_19-1", ap, base, files("SRV19-01"),
         {"decision": "APPROVE", "decision_mode": "auto", "pass": ["SRV_19-1-R01", "SRV_19-1-R02", "SRV_19-1-R03", "SRV_19-1-R04", "G16"]},
         ["TC-031", "TC-027", "TC-015"])
    case("SRV19-02", "Tank capacity differs -> RETURN", "SRV_19-1", ap, {**base, "vehicle_plate": "UAQ 77121"},
         files("SRV19-02", cap=4200, plate="UAQ 77121"), {"decision": "RETURN", "decision_mode": "auto", "fail": ["SRV_19-1-R03"]}, ["TC-007"])
    case("SRV19-03", "Vehicle is not a tanker -> REJECT recommended", "SRV_19-1", ap, {**base, "vehicle_plate": "UAQ 77122"},
         files("SRV19-03", vtype="Pick-up", plate="UAQ 77122"), {"decision": "REJECT", "decision_mode": "recommended", "fail": ["SRV_19-1-R02"]}, ["TC-007"])


def build_bp02() -> None:
    m = P["mohammed"]
    REG["registers"]["consultants"][E["bayan"]["tl"]] = {"license_no": E["bayan"]["tl"], "name": E["bayan"]["name"], "status": "active", "grade": "A"}
    base = {"building_permit_type": "new", "building_usage": "Residential annex", "built_up_area_m2": 92, "building_ratio": 7,
            "parcel_id": "410-22-0087", "consultant_tl_no": E["bayan"]["tl"]}

    def files(cid, area=92):
        cons = E["bayan"]["name"]
        mk = lambda f, t, fl: (f, doc_letter(d(cid) / f, issuer=cons, title=t, fields=fl))  # noqa: E731
        arch = mk("architectural.pdf", "Architectural Drawings", [("Project Title", "Residential annex"), ("Plot No", "87"), ("Owner Name", m["name_en"]),
                                                                  ("Consultant Name", cons), ("Drawing Date", D(2026, 9, 1)), ("Revision", "R1"),
                                                                  ("Sheets Present", "Site plan; Floor plan; Elevations; Sections"),
                                                                  ("Built Up Area m2", str(area)), ("Area Schedule", f"Ground {area} m2"), ("Floors", "1"),
                                                                  ("Issuing Authority", "Classified UAQ consultant")])
        strd = mk("structural.pdf", "Structural Drawings", [("Project Title", "Residential annex"), ("Plot No", "87"), ("Consultant Name", cons),
                                                             ("Structural Engineer", "Eng. Rashed Obaid"), ("Drawing Nos", "S-01; S-02"),
                                                             ("Issuing Authority", "Classified UAQ consultant")])
        calc = mk("calculations.pdf", "Structural Calculations", [("Project Title", "Residential annex"), ("Plot No", "87"),
                                                                   ("Structural Engineer", "Eng. Rashed Obaid"), ("Design Code", "ACI 318"),
                                                                   ("Issuing Authority", "Classified UAQ consultant")])
        proj = ("project_letter.pdf", doc_letter(d(cid) / "project_letter.pdf", issuer=m["name_en"], title="Letter describing the project", stamp=False,
                                                 fields=[("Plot No", "87"), ("Description", "Ground-floor residential annex"), ("Area m2", str(area)),
                                                         ("Date", D(2026, 9, 5))]))
        sk = ("sketch.pdf", doc_letter(d(cid) / "sketch.pdf", issuer=m["name_en"], title="Proposed Sketch", stamp=False, signature=False,
                                       fields=[("Dimensions", "10 x 9.2 m"), ("Location on Plot", "Rear setback"), ("Plot No", "87"), ("Area m2", str(area))]))
        lvl = ("level_cert.pdf", make_pdf(d(cid) / "level_cert.pdf", issuer_en="UAQ Urban Planning Department", title_en="Land Levelling Certificate",
                                          fields=[("Plot No", "87"), ("Level Value", "+0.45 m"), ("Issue Date", D(2026, 5, 3)),
                                                  ("Issuing Authority", "UAQ Urban Planning Department")], stamp=True))
        noc = ("noc_cd.pdf", doc_noc(d(cid) / "noc_cd.pdf", issuer="UAQ Civil Defence (Ministry of Interior)", title="Civil Defence NOC",
                                     number=f"CD-NOC-{cid}", plot="87"))
        site = ("site_plan.pdf", doc_site_plan(d(cid) / "site_plan.pdf", parcel="410-22-0087", plot="87", owner=m["name_en"]))
        return [("ARCH_DRAWINGS", *arch), ("NOC_CIVIL_DEFENCE", *noc), ("SITE_PLAN", *site), ("PROJECT_LETTER", *proj), ("PROPOSED_SKETCH", *sk),
                ("STR_CALCS", *calc), ("LEVEL_CERT", *lvl), ("STR_DRAWINGS", *strd)]

    def fl(cid, area=92):
        return [(slot, name, "application/pdf", data) for slot, name, data in files(cid, area)]

    case("BP02-01", "Building permit <= 100 m2 - recommended approval (8 documents)", "BP02", indiv("mohammed"), base, fl("BP02-01"),
         {"decision": "APPROVE", "decision_mode": "recommended", "pass": ["BP02-R01", "BP02-R02", "BP02-R03", "BP02-R04", "BP02-R05", "G28"]},
         ["TC-007", "TC-032", "TC-030"])
    case("BP02-02", "Built-up area 120 m2 exceeds limit -> REJECT recommended", "BP02", indiv("mohammed"), {**base, "built_up_area_m2": 120},
         fl("BP02-02", 120), {"decision": "REJECT", "fail": ["BP02-R01"]}, ["TC-007", "TC-033"])


def build_eco() -> None:
    REG["registers"]["ibdaa_activities"].update({"Home-based handicrafts": {"ibdaa_eligible": True, "level": 6},
                                                 "Online sale of perfumes": {"ibdaa_eligible": True, "level": 6},
                                                 "General trading": {"ibdaa_eligible": False, "level": 4}})
    for e in E.values():
        REG["registers"]["trade_names"][e["name"]] = {"status": "licensed", "license_no": e["tl"]}
        REG["registers"]["licences"][e["tl"]] = {"license_no": e["tl"], "trade_name_en": e["name"], "status": "active",
                                                 "expiry_date": D(2027, 6, 30), "members": [P[e["signatory"]]["name_en"]]}
    REG["registers"]["trade_names"]["Desert Pearl Trading"] = {"status": "reserved"}
    base = {"trade_name_keywords": "handmade gifts", "main_activity": "Home-based handicrafts", "trade_name": "Sara Handmade Gifts",
            "activities": "Home-based handicrafts", "license_email": "sara@example.ae", "social_media_site": "instagram.com/sarahandmade",
            "region": "Al Salamah", "address": "Villa 12, Street 4", "map_address": "Al Salamah, UAQ", "map_location": "25.52,55.60",
            "terms_accepted": "yes"}

    def eid(cid, who):
        return [("APPLICANT_EID", "emirates_id.pdf", "application/pdf", doc_eid(d(cid) / "emirates_id.pdf", who))]

    case("IBDAA-01", "Ibdaa licence - Arab resident aged 30 - STP approve", "ECO-IBDAA", indiv("sara"), base, eid("IBDAA-01", "sara"),
         {"decision": "APPROVE", "decision_mode": "auto", "pass": ["ECO-IBDAA-R01", "ECO-IBDAA-R02", "ECO-IBDAA-R04"]}, ["TC-031", "TC-025"])
    case("IBDAA-02", "Ibdaa licence - applicant aged 19 -> REJECT recommended", "ECO-IBDAA", indiv("fatima"),
         {**base, "trade_name": "Fatima Crafts"}, eid("IBDAA-02", "fatima"), {"decision": "REJECT", "fail": ["ECO-IBDAA-R02"]}, ["TC-007"])
    case("IBDAA-03", "Ibdaa licence - non-Arab resident -> REJECT recommended", "ECO-IBDAA", indiv("ahmed"),
         {**base, "trade_name": "Khan Perfumes Online", "main_activity": "Online sale of perfumes"}, eid("IBDAA-03", "ahmed"),
         {"decision": "REJECT", "fail": ["ECO-IBDAA-R01"]}, ["TC-007"])
    case("IBDAA-04", "Ibdaa licence - trade name with blocked word -> RETURN", "ECO-IBDAA", indiv("sara"),
         {**base, "trade_name": "Lucky Casino Crafts"}, eid("IBDAA-04", "sara"), {"decision": "RETURN", "fail": ["ECO-IBDAA-R04"]}, ["TC-007", "TC-033"])
    case("RTN-01", "Reserve trade name - available name -> recommended approval", "ECO-RTN", indiv("sara"),
         {"legal_type": "Sole Proprietorship", "business_activity": "Handicrafts", "trade_name_en": "Sara Al Hosani Crafts",
          "trade_name_ar": "سارة الحوسني للحرف", "booking_period_months": "6"}, [],
         {"decision": "APPROVE", "decision_mode": "recommended", "pass": ["ECO-RTN-R01", "ECO-RTN-R02", "ECO-RTN-R04"]}, ["TC-007"])
    case("RTN-02", "Reserve trade name - name already licensed -> RETURN", "ECO-RTN", indiv("sara"),
         {"legal_type": "LLC", "business_activity": "Transport", "trade_name_en": "Al Noor Transport LLC", "trade_name_ar": "النور للنقل",
          "booking_period_months": "5"}, [], {"decision": "ANY", "fail": ["ECO-RTN-R01", "ECO-RTN-R04"]}, ["TC-007"])
    case("LICINQ-01", "Licence inquiry - licence found - STP approve", "ECO-LIC-INQ", indiv("khalid"),
         {"license_no": "UAQ-TL-100245", "trade_name": "Al Noor Transport LLC", "detail_level": "public"}, [],
         {"decision": "APPROVE", "decision_mode": "auto", "pass": ["ECO-LIC-INQ-R01"]}, ["TC-031"])
    case("LICINQ-02", "Licence inquiry - licence not found -> RETURN", "ECO-LIC-INQ", indiv("khalid"),
         {"license_no": "UAQ-TL-999999", "trade_name": "Unknown Est", "detail_level": "public"}, [],
         {"decision": "RETURN", "fail": ["ECO-LIC-INQ-R01"]}, ["TC-007"])


def build_tad() -> None:
    e = E["sands"]
    ap = estab("sands")
    start, end = D(2026, 11, 20), D(2026, 11, 22)
    base = {"trade_license_no": e["tl"], "event_name_en": "Winter Family Fun Days", "event_category": "Family entertainment",
            "venue_name": "UAQ Marina Hall", "venue_location": "UAQ Marina Hall, Corniche Road", "start_date": start, "end_date": end,
            "daily_start_time": "16:00", "daily_end_time": "23:00", "ticketed": "yes"}

    def files(cid, ins_end=D(2026, 11, 30), lessee=None):
        tl = doc_tl(d(cid) / "trade_license.pdf", "sands")
        eid = doc_eid(d(cid) / "emirates_id.pdf", "omar")
        pp = doc_passport(d(cid) / "passport.pdf", "omar")
        venue = doc_letter(d(cid) / "venue_rental.pdf", issuer="UAQ Marina Hall Management", title="Venue Rental Agreement",
                           fields=[("Lessor Name", "UAQ Marina Hall Management"), ("Lessee Name", lessee or e["name"]), ("Venue Name", "UAQ Marina Hall"),
                                   ("Venue Location", "UAQ Marina Hall, Corniche Road"), ("Start Date", D(2026, 11, 19)), ("End Date", D(2026, 11, 23)),
                                   ("Amount AED", "45000")])
        cctv = doc_letter(d(cid) / "cctv_contract.pdf", issuer="Future Vision Security Systems", title="CCTV Installation Contract",
                          fields=[("Provider Name", "Future Vision Security Systems"), ("Client Name", e["name"]),
                                  ("Location", "UAQ Marina Hall, Corniche Road"), ("Start Date", D(2026, 11, 18)), ("Number of Cameras", "24"),
                                  ("Issuing Authority", "Approved security systems company")])
        ins = doc_letter(d(cid) / "insurance.pdf", issuer="Emirates National Insurance (UAE-licensed insurer)", title="Event Insurance Policy",
                         signature=False, fields=[("Policy No", f"EVT-{cid}"), ("Insurer Name", "Emirates National Insurance"),
                                                  ("Insured Name", e["name"]), ("Start Date", D(2026, 11, 15)), ("Expiry Date", ins_end),
                                                  ("Cover Type", "Public liability"), ("Issuing Authority", "UAE-licensed insurer")])
        return [("EMIRATES_ID", "emirates_id.pdf", "application/pdf", eid), ("PASSPORT", "passport.pdf", "application/pdf", pp),
                ("VENUE_RENTAL_AGREEMENT", "venue_rental.pdf", "application/pdf", venue), ("TRADE_LICENSE_COPY", "trade_license.pdf", "application/pdf", tl),
                ("CAMERA_SETUP_CONTRACT", "cctv_contract.pdf", "application/pdf", cctv), ("INSURANCE_DOCUMENT", "insurance.pdf", "application/pdf", ins)]

    case("TAD1-01", "Recreational event permit - recommended approval (6 documents, Digital UAQ licence)", "SR_TAD_1", ap, base, files("TAD1-01"),
         {"decision": "APPROVE", "decision_mode": "recommended", "pass": ["SR_TAD_1-R01", "SR_TAD_1-R03", "SR_TAD_1-R04", "SR_TAD_1-R06", "G30", "G27"]},
         ["TC-007", "TC-030", "TC-021"])
    case("TAD1-02", "Event starts in 5 days -> RETURN (lead time P37)", "SR_TAD_1", ap, {**base, "start_date": D(2026, 10, 20), "end_date": D(2026, 10, 21)},
         files("TAD1-02"), {"decision": "RETURN", "fail": ["SR_TAD_1-R03"]}, ["TC-007"])
    case("TAD1-03", "Insurance ends before the event -> RETURN", "SR_TAD_1", ap, base, files("TAD1-03", ins_end=D(2026, 11, 21)),
         {"decision": "RETURN", "fail": ["SR_TAD_1-R06"]}, ["TC-007"])
    fl = files("TAD1-04")
    tl = doc_tl(d("TAD1-04") / "trade_license.pdf", "sands", register=False)  # overwrite with an un-anchored copy
    fl[3] = ("TRADE_LICENSE_COPY", "trade_license.pdf", "application/pdf", tl)
    case("TAD1-04", "Trade licence copy not anchored on Digital UAQ (hash mismatch) -> REJECT recommended (G30)", "SR_TAD_1", ap, base, fl,
         {"decision": "REJECT", "fail": ["G30"]}, ["TC-026", "BR-010"],
         notes="The licence number exists but this file's hash is not one of the anchored hashes.")


def build_ip01_tc01_bd01_srv42_srv39() -> None:
    m = P["mohammed"]
    REG["registers"]["contractors"][E["coastal"]["tl"]] = {"license_no": E["coastal"]["tl"], "status": "active", "grade": "B"}
    REG["registers"]["contractors"][E["binrashid"]["tl"]] = {"license_no": E["binrashid"]["tl"], "status": "active", "grade": "A"}
    base = {"parcel_id": "410-22-0087", "building_permit_no": "BP-2025-001234", "location": "internal", "area_m2": 120,
            "contractor_tl_no": E["coastal"]["tl"]}
    tl = doc_tl(d("IP01-01") / "contractor_license.pdf", "coastal")
    case("IP01-01", "Interlock permit (internal) - STP approve", "IP01", indiv("mohammed"), base,
         [("TL_CONTRACTOR", "contractor_license.pdf", "application/pdf", tl)],
         {"decision": "APPROVE", "decision_mode": "auto", "pass": ["IP01-R02", "IP01-R03", "IP01-R04", "IP01-R05"]}, ["TC-031"])
    tl = doc_tl(d("IP01-02") / "contractor_license.pdf", "coastal")
    case("IP01-02", "Interlock permit (external public area) -> REFER", "IP01", indiv("mohammed"), {**base, "location": "external"},
         [("TL_CONTRACTOR", "contractor_license.pdf", "application/pdf", tl)], {"decision": "REFER", "fail": ["IP01-R05"]}, ["TC-022"])
    tl = doc_tl(d("IP01-03") / "contractor_license.pdf", "bayan")
    case("IP01-03", "Contractor licence without interlock activity -> REJECT recommended", "IP01", indiv("mohammed"),
         {**base, "contractor_tl_no": E["bayan"]["tl"]}, [("TL_CONTRACTOR", "contractor_license.pdf", "application/pdf", tl)],
         {"decision": "REJECT", "fail": ["IP01-R02"]}, ["TC-007"])
    REG["registers"]["permits"]["BP-2026-004321"] = {"permit_no": "BP-2026-004321", "status": "active", "parcel_id": "410-22-0087"}
    site = doc_site_plan(d("TC01-01") / "site_plan.pdf", parcel="410-22-0087", plot="87", owner=m["name_en"])
    case("TC01-01", "To-whom-it-may-concern certificate - STP approve", "TC01", indiv("mohammed"),
         {"building_permit_no": "BP-2026-004321", "parcel_id": "410-22-0087", "owner_name": m["name_en"], "land_use": "Residential",
          "sector_name": "Al Salamah", "certificate_requested_for": "Bank", "addressed_to": "Emirates NBD"},
         [("SITE_PLAN", "site_plan.pdf", "application/pdf", site)], {"decision": "APPROVE", "decision_mode": "auto"}, ["TC-031"])

    def bd_files(cid, util_decision="No objection", disconnection="Yes"):
        tl = doc_tl(d(cid) / "demolition_contractor.pdf", "binrashid")
        cd = doc_noc(d(cid) / "noc_cd.pdf", issuer="UAQ Civil Defence (Ministry of Interior)", title="Civil Defence NOC", number=f"CD-{cid}", plot="87")
        et = doc_noc(d(cid) / "noc_etisalat.pdf", issuer="e& (Etisalat)", title="Etisalat NOC", number=f"ET-{cid}", plot="87", dtype="DT-NOC-ETISALAT")
        ut = doc_noc(d(cid) / "noc_fewa.pdf", issuer="Etihad Water & Electricity (formerly FEWA)", title="Electricity and Water NOC",
                     number=f"EW-{cid}", plot="87", dtype="DT-NOC-UTIL", decision=util_decision, extra=[("Disconnection Confirmed", disconnection)])
        sp = doc_site_plan(d(cid) / "site_plan.pdf", parcel="410-22-0087", plot="87", owner=m["name_en"])
        return [("TL_DEMOLITION_CONTRACTOR", "demolition_contractor.pdf", "application/pdf", tl), ("NOC_CIVIL_DEFENCE", "noc_cd.pdf", "application/pdf", cd),
                ("NOC_ETISALAT", "noc_etisalat.pdf", "application/pdf", et), ("SITE_PLAN", "site_plan.pdf", "application/pdf", sp),
                ("NOC_UTILITIES", "noc_fewa.pdf", "application/pdf", ut)]

    bd = {"parcel_id": "410-22-0087", "demolition_permit_type": "full", "building_permit_no": "BP-2025-001234",
          "demolition_contractor_tl_no": E["binrashid"]["tl"], "planned_start_date": D(2026, 11, 1)}
    case("BD01-01", "Demolition permit - recommended approval (5 documents, 3 NOCs)", "BD01", indiv("mohammed"), bd, bd_files("BD01-01"),
         {"decision": "APPROVE", "decision_mode": "recommended", "pass": ["BD01-R02", "BD01-R03", "BD01-R04", "BD01-R05", "BD01-R06"]}, ["TC-007"])
    case("BD01-02", "Utilities NOC does not confirm disconnection -> REFER", "BD01", indiv("mohammed"), bd,
         bd_files("BD01-02", util_decision="Conditional", disconnection="No"), {"decision": "REFER", "fail": ["BD01-R04", "BD01-R05"]}, ["TC-022"])
    REG["registers"]["health_cards"]["HC-778812"] = {"card_no": "HC-778812", "id_number": P["ahmed"]["eid"], "status": "expired"}
    pp = doc_passport(d("SRV42-01") / "passport.pdf", "ahmed")
    case("SRV42-01", "Health card renewal with passport (alternative document) -> recommended approval", "SRV_42",
         indiv("ahmed", passport_no=P["ahmed"]["passport"], emirates_id=P["ahmed"]["eid"]),
         {"request_type": "renew", "occupation": "Food handler", "employer_tl_no": E["noor"]["tl"], "existing_health_card_no": "HC-778812"},
         [("ID_DOCUMENT", "passport.pdf", "application/pdf", pp)],
         {"decision": "APPROVE", "decision_mode": "recommended", "pass": ["SRV_42-R01", "SRV_42-R02", "G05"]}, ["TC-007", "FR-005"])
    k = E["noor"]
    m2 = doc_mulkiya(d("SRV39-01") / "equipment.pdf", plate="UAQ 55001", owner_name=k["name"], owner_id=k["tl"], vehicle_type="Mobile crane")
    case("SRV39-01", "Automated work permit - equipment eligible - STP approve", "SRV_39", estab("noor"),
         {"equipment_plate_or_serial": "UAQ 55001", "equipment_type": "Mobile crane", "origin": "inside", "work_location": "UAQ Free Zone",
          "work_period": "2 weeks"}, [("EQUIPMENT_OWNERSHIP", "equipment.pdf", "application/pdf", m2)],
         {"decision": "APPROVE", "decision_mode": "auto"}, ["TC-031"])
    # G20 document reuse: the SRV02-01 Mulkiya submitted by a different applicant
    src = (DOCS / "SRV02-15" / "mulkiya.pdf").read_bytes()
    (d("SRV02-14")).mkdir(parents=True, exist_ok=True)
    (d("SRV02-14") / "mulkiya.pdf").write_bytes(src)
    case("SRV02-14", "Document already used by another applicant -> REFER (G20)", "SRV_02", estab("coastal"),
         {"vehicle_plate": "UAQ 41290", "parking_area": 1, "reservation_period": "1 month"},
         [("VEHICLE_OWNERSHIP", "mulkiya.pdf", "application/pdf", src)], {"decision": "REFER", "fail": ["G20"]}, ["TC-028"],
         notes="Runs after SRV02-15, which submitted the same file for a different applicant.")


def build_batch2() -> None:
    """Services covered by sdf/expressions/batch2.yaml: happy path and failure cases."""
    m, w = P["mohammed"], E["waha"]
    REG["registers"]["contractors"][w["tl"]] = {"license_no": w["tl"], "status": "active", "grade": "A"}
    plot = [("Plot No", "87")]

    # ECO-TWIMC (Full AI / STP, no documents)
    tw = {"license_no": E["noor"]["tl"], "addressee": "Emirates NBD", "purpose": "Opening a corporate bank account",
          "language": "English", "submitter_type": "Self"}
    case("TWIMC-01", "To-whom-it-may-concern certificate - licence member - STP approve", "ECO-TWIMC", estab("noor"), tw, [],
         {"decision": "APPROVE", "decision_mode": "auto", "pass": ["ECO-TWIMC-R01", "ECO-TWIMC-R02", "ECO-TWIMC-R03"]}, ["TC-031"])
    case("TWIMC-02", "To-whom-it-may-concern certificate - requester not on the licence -> REJECT (R02)", "ECO-TWIMC", estab("sands"), tw, [],
         {"decision": "REJECT", "fail": ["ECO-TWIMC-R02"], "pass": ["ECO-TWIMC-R01"]}, ["TC-007", "TC-022"])
    case("TWIMC-03", "To-whom-it-may-concern certificate - licence not in the DED register -> RETURN (R01)", "ECO-TWIMC", estab("noor"),
         {**tw, "license_no": "UAQ-TL-999999"}, [], {"decision": "RETURN", "fail": ["ECO-TWIMC-R01"]}, ["TC-007"])

    # Municipality permits on BP-2025-001234 (parcel 410-22-0087, plot 87)
    def tl(cid, est="waha"):
        return ("TL_CONTRACTOR", "contractor_license.pdf", "application/pdf", doc_tl(d(cid) / "contractor_license.pdf", est))

    def site(cid, land_use="Residential"):
        return ("SITE_PLAN", "site_plan.pdf", "application/pdf",
                doc_site_plan(d(cid) / "site_plan.pdf", parcel="410-22-0087", plot="87", owner=m["name_en"], land_use=land_use))

    def sketch(cid, area, dims):
        return ("PROPOSED_SKETCH", "sketch.pdf", "application/pdf",
                doc_letter(d(cid) / "sketch.pdf", issuer=w["name"], title="Proposed Sketch", stamp=False, signature=False,
                           fields=[("Dimensions", dims), ("Location on Plot", "Rear setback"), *plot, ("Area m2", str(area))]))

    def noc_cd(cid, decision="No objection"):
        return ("NOC_CIVIL_DEFENCE", "noc_cd.pdf", "application/pdf",
                doc_noc(d(cid) / "noc_cd.pdf", issuer="UAQ Civil Defence (Ministry of Interior)", title="Civil Defence NOC",
                        number=f"CD-{cid}", plot="87", decision=decision))

    dp = {"building_permit_type": "new", "building_usage": "Residential villa", "building_permit_no": "BP-2025-001234",
          "works_description": "Exterior gypsum and stone decoration of the villa facade", "contractor_tl_no": w["tl"]}
    case("DP01-01", "Decorative permit - recommended approval (3 documents)", "DP01", indiv("mohammed"), dp,
         [noc_cd("DP01-01"), site("DP01-01"), tl("DP01-01")],
         {"decision": "APPROVE", "decision_mode": "recommended", "pass": ["DP01-R01", "DP01-R02", "DP01-R03", "DP01-R04"]}, ["TC-007"])
    case("DP01-02", "Decorative permit - contractor licence without a decoration activity -> REJECT (R02)", "DP01", indiv("mohammed"),
         {**dp, "contractor_tl_no": E["coastal"]["tl"]}, [noc_cd("DP01-02"), site("DP01-02"), tl("DP01-02", "coastal")],
         {"decision": "REJECT", "fail": ["DP01-R02"], "pass": ["DP01-R01", "DP01-R04"]}, ["TC-007"])
    case("DP01-03", "Decorative permit - Civil Defence NOC rejected -> REFER (R03)", "DP01", indiv("mohammed"), dp,
         [noc_cd("DP01-03", decision="Rejected"), site("DP01-03"), tl("DP01-03")],
         {"decision": "REFER", "fail": ["DP01-R03"], "pass": ["DP01-R01", "DP01-R02"]}, ["TC-022"])

    bp3 = {"building_permit_type": "new", "building_usage": "Residential", "building_ratio": 5, "built_up_area_m2": 40,
           "building_permit_no": "BP-2025-001234", "canopy_location": "internal", "contractor_tl_no": w["tl"]}

    def bp3_files(cid, area=40):
        lvl = make_pdf(d(cid) / "level_cert.pdf", issuer_en="UAQ Urban Planning Department", title_en="Land Levelling Certificate",
                       fields=[*plot, ("Level Value", "+0.45 m"), ("Issue Date", D(2026, 5, 3)),
                               ("Issuing Authority", "UAQ Urban Planning Department")], stamp=True)
        return [tl(cid), sketch(cid, area, "8 x 5 m"), site(cid), ("LEVEL_CERT", "level_cert.pdf", "application/pdf", lvl)]

    case("BP03-01", "Canopy permit (internal) - recommended approval (4 documents)", "BP03", indiv("mohammed"), bp3, bp3_files("BP03-01"),
         {"decision": "APPROVE", "decision_mode": "recommended",
          "pass": ["BP03-R01", "BP03-R02", "BP03-R03", "BP03-R04", "BP03-R05", "BP03-R06"]}, ["TC-007", "TC-032"])
    case("BP03-02", "Canopy permit (external) -> REFER for officer review (R06)", "BP03", indiv("mohammed"), {**bp3, "canopy_location": "external"},
         bp3_files("BP03-02"), {"decision": "REFER", "fail": ["BP03-R06"], "pass": ["BP03-R04"]}, ["TC-022"])
    case("BP03-03", "Canopy permit - sketch area 55 m2 vs 40 m2 applied -> RETURN (R04)", "BP03", indiv("mohammed"), bp3,
         bp3_files("BP03-03", area=55), {"decision": "RETURN", "fail": ["BP03-R04"], "pass": ["BP03-R06"]}, ["TC-030", "TC-033"])

    bp4 = {"building_permit_type": "addition", "building_usage": "Residential", "building_ratio": 5, "built_up_area_m2": 50,
           "building_permit_no": "BP-2025-001234", "pool_dimensions_m": 10, "pool_area_m2": 50, "contractor_tl_no": w["tl"]}
    case("BP04-01", "Swimming-pool permit - every deterministic check passes; pool dimensions LLM-judged -> REFER", "BP04", indiv("mohammed"), bp4,
         [tl("BP04-01"), site("BP04-01"), sketch("BP04-01", 50, "10 x 5 m")],
         {"decision": "REFER", "pass": ["BP04-R01", "BP04-R02", "BP04-R03", "BP04-R04", "BP04-R06"], "uncertain": ["BP04-R05"]}, ["TC-007"],
         notes="BP04-R05 stays LLM-judged (free-text sketch dimensions); with the mock LLM it is UNCERTAIN, so the case is referred.")
    case("BP04-02", "Swimming-pool permit - applicant is not the site-plan owner -> REJECT (R04)", "BP04", indiv("ahmed"), bp4,
         [tl("BP04-02"), site("BP04-02"), sketch("BP04-02", 50, "10 x 5 m")],
         {"decision": "REJECT", "fail": ["BP04-R04"], "pass": ["BP04-R02", "BP04-R03"]}, ["TC-022"])

    # SRE-06 molding permit (STP)
    sre = {"building_permit_no": "BP-2025-001234", "floor_number": "First floor", "structural_element": "Slab", "night_molding_permit": "No"}

    def sre_files(cid, fewa="No objection"):
        cons = E["bayan"]["name"]
        et = doc_noc(d(cid) / "noc_etisalat.pdf", issuer="e& (Etisalat)", title="Etisalat NOC", number=f"ET-{cid}", plot="87", dtype="DT-NOC-ETISALAT")
        fw = doc_noc(d(cid) / "noc_fewa.pdf", issuer="Etihad Water & Electricity (formerly FEWA)", title="Electricity and Water NOC",
                     number=f"EW-{cid}", plot="87", dtype="DT-NOC-UTIL", decision=fewa)
        up = doc_noc(d(cid) / "noc_upd.pdf", issuer="UAQ Urban Planning Department", title="Urban Planning Department Approval",
                     number=f"UPD-{cid}", plot="87", dtype="DT-NOC-UPD", extra=[("Reference No", f"UPD-{cid}"), ("Parcel ID", "410-22-0087")])
        cd = doc_noc(d(cid) / "noc_cd.pdf", issuer="UAQ Civil Defence (Ministry of Interior)", title="Civil Defence NOC", number=f"CD-{cid}", plot="87")
        arch = doc_letter(d(cid) / "layout_drawings.pdf", issuer=cons, title="Architectural Drawings",
                          fields=[("Project Title", "Private villa"), *plot, ("Owner Name", m["name_en"]), ("Consultant Name", cons),
                                  ("Drawing Date", D(2026, 2, 1)), ("Revision", "R2"), ("Sheets Present", "Floor plans; Elevations; Sections"),
                                  ("Built Up Area m2", "420"), ("Area Schedule", "Ground 220 m2; First 200 m2"), ("Floors", "2"),
                                  ("Issuing Authority", "Classified UAQ consultant")])
        letter = doc_letter(d(cid) / "consultant_letter.pdf", issuer=cons, title="Consultant Letter", footer="رسالة / خطاب الاستشاري",
                            fields=[("Consultant Name", cons), ("Plot Number", "87"), ("Subject", "First floor Slab inspected and ready for casting"),
                                    ("Date", D(2026, 10, 12)), ("Permit Number", "BP-2025-001234"), ("Completion Pct", "35"),
                                    ("Issuing Authority", "Classified UAQ consultant")])
        no = "BP-2025-001234"  # DT-STR-INSP has no certificate number: the inspection is anchored by its permit number
        insp = make_pdf(d(cid) / "str_check.pdf", issuer_en="UAQ Municipality", issuer_ar="بلدية أم القيوين",
                        title_en="Structural Inspection Certificate", title_ar="شهادة / تقرير التدقيق الإنشائي",
                        fields=[("Permit No", "BP-2025-001234"), *plot, ("Inspection Stage", "SLAB_1"), ("Inspection Date", D(2026, 9, 20)),
                                ("Result", "Pass"), ("Inspector", "Eng. Saeed Al Ali"), ("Issuing Authority", "UAQ Municipality")],
                        qr_payload=f"{VERIFY}/DT-STR-INSP/{no}", e_document=True, stamp=True, signature=True)
        reg_documents(no, "DT-STR-INSP", insp, {"permit_no": "BP-2025-001234"}, issuer="UAQ Municipality")
        return [("NOC_ETISALAT", "noc_etisalat.pdf", "application/pdf", et), ("NOC_FEWA", "noc_fewa.pdf", "application/pdf", fw),
                ("NOC_UPD", "noc_upd.pdf", "application/pdf", up), ("NOC_CIVIL_DEFENCE", "noc_cd.pdf", "application/pdf", cd),
                ("LAYOUT_DRAWINGS", "layout_drawings.pdf", "application/pdf", arch),
                ("CONSULTANT_APPROVAL_LETTER", "consultant_letter.pdf", "application/pdf", letter),
                ("LATEST_STR_CHECK", "str_check.pdf", "application/pdf", insp)]

    case("SRE06-01", "Molding permit - STP approve (4 NOCs, drawings, consultant letter)", "SRE-06", indiv("mohammed"), sre, sre_files("SRE06-01"),
         {"decision": "APPROVE", "decision_mode": "auto", "pass": ["SRE-06-R01", "SRE-06-R02", "SRE-06-R03", "SRE-06-R04", "SRE-06-R05"]},
         ["TC-031"])
    case("SRE06-02", "Molding permit - night moulding requested -> REFER (R05)", "SRE-06", indiv("mohammed"),
         {**sre, "night_molding_permit": "Yes"}, sre_files("SRE06-02"), {"decision": "REFER", "fail": ["SRE-06-R05"], "pass": ["SRE-06-R03"]},
         ["TC-022"])
    case("SRE06-03", "Molding permit - FEWA NOC conditional -> REFER (R02)", "SRE-06", indiv("mohammed"), sre, sre_files("SRE06-03", fewa="Conditional"),
         {"decision": "REFER", "fail": ["SRE-06-R02"], "pass": ["SRE-06-R01", "SRE-06-R03"]}, ["TC-022"])

    # SR_TAD_2 entertainment show (provider lists L26 pending -> R06 / R08 LLM-judged, so the best outcome is REFER)
    e = E["sands"]
    start, end = D(2026, 11, 20), D(2026, 11, 22)
    tad = {"trade_license_no": e["tl"], "event_name_en": "UAQ Comedy Nights", "event_category": "Entertainment show",
           "venue_name": "UAQ Marina Hall", "venue_location": "UAQ Marina Hall, Corniche Road", "start_date": start, "end_date": end,
           "daily_start_time": "19:00", "daily_end_time": "23:00", "ticketed": "yes", "show_type": "Live stand-up comedy", "performers_count": 6}

    def tad_files(cid, sec_end=D(2026, 11, 23), letter_end=end):
        loc = "UAQ Marina Hall, Corniche Road"
        letter = doc_letter(d(cid) / "request_letter.pdf", issuer=e["name"], title="Permit Request Letter Addressed to TAD",
                            title_ar="خطاب طلب التصريح الموجه إلى دائرة السياحة والآثار",
                            fields=[("Addressee", "Tourism & Archaeology Department - Umm Al Quwain"), ("Establishment Name", e["name"]),
                                    ("Permit Subject", "Permit for entertainment shows"), ("Date", D(2026, 10, 10)), ("Trade License No", e["tl"]),
                                    ("Event Name", "UAQ Comedy Nights"), ("Venue", "UAQ Marina Hall"), ("Start Date", start), ("End Date", letter_end),
                                    ("Signatory Name", P["omar"]["name_en"])])
        sec = doc_letter(d(cid) / "security_contract.pdf", issuer="Shield Guard Security Services", title="Security Services Contract",
                         fields=[("Provider Name", "Shield Guard Security Services"), ("Client Name", e["name"]), ("Location", loc),
                                 ("Start Date", D(2026, 11, 19)), ("End Date", sec_end), ("Provider License No", "MOI-SEC-0412"), ("Guards Count", "12"),
                                 ("Date", D(2026, 10, 5)), ("Issuing Authority", "Private security company licensed by the Ministry of Interior")])
        cam = doc_letter(d(cid) / "cctv_contract.pdf", issuer="Future Vision Security Systems", title="CCTV Installation Contract",
                         fields=[("Provider Name", "Future Vision Security Systems"), ("Client Name", e["name"]), ("Location", loc),
                                 ("Start Date", D(2026, 11, 18)), ("End Date", D(2026, 11, 23)), ("Number of Cameras", "16"),
                                 ("Issuing Authority", "Approved security systems company")])
        return [("TRADE_LICENSE_COPY", "trade_license.pdf", "application/pdf", doc_tl(d(cid) / "trade_license.pdf", "sands")),
                ("PERMIT_SUBJECT_LETTER", "request_letter.pdf", "application/pdf", letter),
                ("SECURITY_CONTRACT", "security_contract.pdf", "application/pdf", sec), ("CAMERA_CONTRACT", "cctv_contract.pdf", "application/pdf", cam),
                ("PASSPORT", "passport.pdf", "application/pdf", doc_passport(d(cid) / "passport.pdf", "omar")),
                ("EMIRATES_ID", "emirates_id.pdf", "application/pdf", doc_eid(d(cid) / "emirates_id.pdf", "omar"))]

    case("TAD2-01", "Entertainment show permit - every deterministic check passes; provider list (L26) pending -> REFER", "SR_TAD_2", estab("sands"),
         tad, tad_files("TAD2-01"),
         {"decision": "REFER", "pass": ["SR_TAD_2-R01", "SR_TAD_2-R02", "SR_TAD_2-R03", "SR_TAD_2-R04", "SR_TAD_2-R05", "SR_TAD_2-R07"],
          "uncertain": ["SR_TAD_2-R06", "SR_TAD_2-R08"]}, ["TC-007", "TC-021"],
         notes="R06 / R08 stay LLM-judged until TAD supplies the accepted provider list L26 (Q-38).")
    case("TAD2-02", "Entertainment show permit - security contract ends before the event -> R05 fails", "SR_TAD_2", estab("sands"), tad,
         tad_files("TAD2-02", sec_end=D(2026, 11, 21)), {"decision": "REFER", "fail": ["SR_TAD_2-R05"], "pass": ["SR_TAD_2-R07"]}, ["TC-007"])
    case("TAD2-03", "Entertainment show permit - request letter dates differ from the application -> R03 fails", "SR_TAD_2", estab("sands"), tad,
         tad_files("TAD2-03", letter_end=D(2026, 11, 25)), {"decision": "REFER", "fail": ["SR_TAD_2-R03"], "pass": ["SR_TAD_2-R05"]}, ["TC-030"])


def standalone_docs() -> None:
    """Documents for the document-intelligence playground and DI tests (TC-002..TC-006)."""
    sd = OUT / "standalone"
    sd.mkdir(parents=True, exist_ok=True)
    doc_eid(sd / "emirates_id.pdf", "mohammed")
    doc_tl(sd / "trade_license.pdf", "noor")
    doc_site_plan(sd / "site_plan.pdf", parcel="410-22-0087", plot="87", owner=P["mohammed"]["name_en"])
    pdf = doc_mulkiya(sd / "mulkiya.pdf", plate="UAQ 41235", owner_name=E["noor"]["name"], owner_id=E["noor"]["tl"])
    pdf_to_scan(pdf, sd / "mulkiya_scan.jpg")
    pdf_to_scan(pdf, sd / "mulkiya_copy_move.jpg", paste_patch=True)
    make_logo(sd / "logo_clean.png")
    make_logo(sd / "logo_flagged.png", bad=True)


def main() -> int:
    if OUT.exists():
        for sub in ("documents", "applications", "standalone"):
            shutil.rmtree(OUT / sub, ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)
    build_srv02()
    build_ed01()
    build_srv19()
    build_bp02()
    build_eco()
    build_tad()
    build_ip01_tc01_bd01_srv42_srv39()
    build_batch2()
    standalone_docs()
    (OUT / "applications").mkdir(exist_ok=True)
    for c in CASES:
        (OUT / "applications" / f"{c['case_id']}.json").write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "registers.json").write_text(json.dumps(REG, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "manifest.json").write_text(json.dumps({"submission_date": SUBMISSION.isoformat(), "cases": [
        {k: c[k] for k in ("case_id", "title", "service_id", "tags", "expect", "notes")} for c in CASES]}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(CASES)} cases, {sum(len(c['application']['attachments']) for c in CASES)} attachments, "
          f"{len(REG['documents'])} registry documents -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
