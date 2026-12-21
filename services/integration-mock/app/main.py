"""integration-mock - stand-in for the UAQ systems the IDP integrates with (BRD 8):

* INT-03 UAQ registers (permits, contractors, consultants, engineers, land, deposits, health cards,
  fines, DED licences, trade names, Ibdaa activities) - read-only lookups
* Digital Umm Al Quwain document / data verification (blockchain anchors, G30, BRD 10.14)
* Issuer QR verification services (G13)
* INT-04 Permit / Licensing system update receiver and the Digital UAQ webhook receiver (FR-024/025/027)

Data comes from REGISTERS_FILE (generated with the test data). Replace this service with the
real adapters in production; the HTTP contracts stay the same.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import os
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from idp_common.config import BaseServiceSettings
from idp_common.security import Principal
from idp_common.service import ServiceRuntime, create_app
from idp_common.textmatch import name_similarity, norm_id


def _find_test_data() -> str:
    p = Path(__file__).resolve().parent
    for parent in [p, *p.parents]:
        f = parent / "test-data" / "registers.json"
        if f.is_file():
            return str(f)
    return "/app/test-data/registers.json"


class Settings(BaseServiceSettings):
    service_name: str = "integration-mock"
    db_schema: str = "integration"
    registers_file: str = _find_test_data()
    webhook_secret: str = "webhook-secret-change-me"
    unavailable_registers: str = ""  # comma list to simulate outages (R-06)


S = Settings()
rt = ServiceRuntime(S)
router = APIRouter(prefix="/v1")
DATA: dict = {}
EVENTS: list[dict] = []
UPDATES: list[dict] = []
READ = rt.require(scopes=["registers:read"], roles=["admin", "approver", "reviewer", "sdf_author"])


def load() -> None:
    p = Path(S.registers_file)
    DATA.clear()
    if p.exists():
        DATA.update(json.loads(p.read_text(encoding="utf-8")))
    DATA.setdefault("registers", {})
    DATA.setdefault("documents", {})


def _find(reg: dict, key: str):
    if key in reg:
        return reg[key]
    nk = norm_id(key)
    for k, v in reg.items():
        if norm_id(k) == nk:
            return v
    return None


@router.get("/registers")
async def list_registers(_: Principal = Depends(READ)):
    return {k: len(v) for k, v in DATA["registers"].items()}


@router.get("/registers/{name}/{key:path}")
async def register_lookup(name: str, key: str, _: Principal = Depends(READ)):
    if name in [x.strip() for x in S.unavailable_registers.split(",") if x.strip()]:
        raise HTTPException(503, f"register {name} unavailable")
    if name == "trade_name_similarity":
        names = list(DATA["registers"].get("trade_names", {}).keys())
        best = max(((n, name_similarity(key, n, strip_legal=True)) for n in names), key=lambda x: x[1], default=(None, 0.0))
        return {"found": True, "record": {"query": key, "nearest": best[0], "max_similarity": best[1]}}
    reg = DATA["registers"].get(name)
    if reg is None:
        raise HTTPException(404, f"unknown register {name}")
    rec = _find(reg, key)
    if rec is None:
        return JSONResponse(status_code=404, content={"found": False})
    return {"found": True, "record": rec}


@router.post("/digital-uaq/verify")
async def digital_uaq_verify(body: dict, _: Principal = Depends(READ)):
    """Blockchain / data verification of a UAQ-issued e-document (number + hash + profile)."""
    number = body.get("number")
    if not number:
        m = re.search(r"/v/[A-Z-]+/([A-Za-z0-9-]+)", body.get("qr_payload") or "")
        number = m.group(1) if m else None
    if not number:
        return {"available": True, "found": False, "status": "number_missing"}
    rec = _find(DATA["documents"], str(number))
    if not rec:
        return {"available": True, "found": False, "status": "not_found", "number": number}
    extracted = body.get("extracted") or {}
    mismatches = []
    for k, v in (rec.get("profile") or {}).items():
        ev = extracted.get(k)
        if ev is None:
            continue
        if isinstance(v, str) and isinstance(ev, str):
            if k.endswith(("_no", "number", "_date")) or re.fullmatch(r"[\d\-/ ]+", v):
                if norm_id(v) != norm_id(ev):
                    mismatches.append({"field": k, "registry": v, "document": ev})
            elif name_similarity(v, ev, strip_legal=True) < 0.85:
                mismatches.append({"field": k, "registry": v, "document": ev})
    hash_match = None
    anchored = rec.get("sha256_list") or ([rec["sha256"]] if rec.get("sha256") else [])
    if anchored and body.get("sha256"):
        hash_match = body["sha256"] in anchored
    return {"available": True, "found": True, "number": number, "doc_type_id": rec.get("doc_type_id"),
            "status": rec.get("status", "active"), "anchor": rec.get("anchor"), "hash_match": hash_match,
            "profile_match": not mismatches, "mismatches": mismatches,
            "document_date": rec.get("document_date"), "expiry_date": rec.get("expiry_date")}


@router.post("/issuers/verify")
async def issuer_verify(body: dict, _: Principal = Depends(READ)):
    payload = body.get("payload") or ""
    m = re.search(r"/v/([A-Z0-9-]+)/([A-Za-z0-9-]+)", payload)
    if not m:
        return {"available": True, "resolved": False, "reason": "payload is not a known issuer verification URL"}
    dt_id, number = m.group(1), m.group(2)
    rec = _find(DATA["documents"], number)
    ext_no = body.get("extracted_number")
    return {"available": True, "resolved": rec is not None, "number": number, "doc_type_id": dt_id,
            "status": (rec or {}).get("status"),
            "payload_matches_document": (norm_id(ext_no) == norm_id(number)) if ext_no else None,
            "issuer": (rec or {}).get("issuer")}


@router.post("/permit-system/updates")
async def permit_update(body: dict, _: Principal = Depends(rt.require(scopes=["idp.decisions:read"], roles=["admin"]))):
    UPDATES.append({"received_at": dt.datetime.now(dt.timezone.utc).isoformat(), "system": "permit", **body})
    return {"accepted": True}


@router.post("/licensing-system/updates")
async def licensing_update(body: dict, _: Principal = Depends(rt.require(scopes=["idp.decisions:read"], roles=["admin"]))):
    UPDATES.append({"received_at": dt.datetime.now(dt.timezone.utc).isoformat(), "system": "licensing", **body})
    return {"accepted": True}


@router.post("/webhooks/digital-uaq")
async def webhook_receiver(request: Request):
    """Simulated Digital UAQ webhook endpoint; verifies the HMAC signature."""
    raw = await request.body()
    sig = request.headers.get("x-idp-signature", "")
    calc = "sha256=" + hmac.new(S.webhook_secret.encode(), raw, hashlib.sha256).hexdigest()
    evt = json.loads(raw or b"{}")
    fail_mode = os.environ.get("WEBHOOK_FAIL_FIRST", "0") == "1" and not any(e["event_id"] == evt.get("event_id") for e in EVENTS)
    EVENTS.append({"event_id": evt.get("event_id"), "signature_valid": hmac.compare_digest(sig, calc), "event": evt,
                   "received_at": dt.datetime.now(dt.timezone.utc).isoformat(), "rejected": fail_mode})
    if fail_mode:
        return JSONResponse(status_code=503, content={"retry": True})
    return {"received": True}


@router.get("/webhooks/events")
async def webhook_events(_: Principal = Depends(READ)):
    return EVENTS[-500:]


@router.get("/updates")
async def updates(_: Principal = Depends(READ)):
    return UPDATES[-500:]


@router.post("/reload")
async def reload(_: Principal = Depends(rt.require(roles=["admin"]))):
    load()
    return {k: len(v) for k, v in DATA["registers"].items()} | {"documents": len(DATA["documents"])}


async def _startup() -> None:
    load()


app = create_app(rt, "UAQ IDP · Integration adapter (mock)", routers=[router], on_startup=[_startup], description=__doc__ or "")
