#!/usr/bin/env python3
"""Minimal Digital UAQ-side client: OAuth2 client-credentials + application submission.

    python tools/idpclient.py submit SRV02-01 [--wait]      submit a test case
    python tools/idpclient.py run-all                         submit every test case and compare with expectations
    python tools/idpclient.py decision <request_id>
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
TD = ROOT / "test-data"
AUTH = os.environ.get("IDP_AUTH_URL", "http://localhost:8001")
API = os.environ.get("IDP_API_URL", "http://localhost:8004")
CLIENT = os.environ.get("IDP_CLIENT_ID", "digital-uaq-portal")
SECRET = os.environ.get("IDP_CLIENT_SECRET", "portal-secret-change-me")


class IDPClient:
    def __init__(self, auth=AUTH, api=API, client_id=CLIENT, secret=SECRET) -> None:
        self.auth, self.api = auth.rstrip("/"), api.rstrip("/")
        self.cid, self.secret = client_id, secret
        self._tok, self._exp = None, 0.0
        self.http = httpx.Client(timeout=300)

    def token(self) -> str:
        if not self._tok or time.time() > self._exp - 30:
            r = self.http.post(f"{self.auth}/oauth2/token", data={"grant_type": "client_credentials"}, auth=(self.cid, self.secret))
            r.raise_for_status()
            self._tok, self._exp = r.json()["access_token"], time.time() + r.json()["expires_in"]
        return self._tok

    def user_token(self, username: str, password: str) -> str:
        r = self.http.post(f"{self.auth}/oauth2/token", data={"grant_type": "password", "client_id": "idp-cli", "username": username,
                                                              "password": password})
        r.raise_for_status()
        return r.json()["access_token"]

    def h(self) -> dict:
        return {"authorization": f"Bearer {self.token()}"}

    @staticmethod
    def load_case(case_id: str) -> dict:
        c = json.loads((TD / "applications" / f"{case_id}.json").read_text(encoding="utf-8"))
        app = c["application"]
        for a in app["attachments"]:
            a["content_base64"] = base64.b64encode((TD / a.pop("file")).read_bytes()).decode()
        return c

    def submit(self, app: dict, wait: bool = True) -> httpx.Response:
        return self.http.post(f"{self.api}/v1/applications", params={"wait": str(wait).lower()}, json=app, headers=self.h())

    def decision(self, ref: str) -> dict:
        r = self.http.get(f"{self.api}/v1/applications/{ref}/decision", headers=self.h())
        r.raise_for_status()
        return r.json()


def check(case: dict, resp: dict) -> list[str]:
    exp = case["expect"]
    problems = []
    if exp.get("decision") not in (None, "ANY") and resp.get("decision") != exp["decision"]:
        problems.append(f"decision {resp.get('decision')} != {exp['decision']}")
    if exp.get("decision_mode") and resp.get("decision_mode") != exp["decision_mode"]:
        problems.append(f"mode {resp.get('decision_mode')} != {exp['decision_mode']}")
    status = {}
    for r in resp.get("rule_results", []):
        status.setdefault(r["rule_id"], set()).add(r["status"])
    for rid in exp.get("fail", []):
        if not ({"FAIL", "UNCERTAIN"} & status.get(rid, set())):
            problems.append(f"{rid} expected FAIL, got {sorted(status.get(rid, {'(absent)'}))}")
    for rid in exp.get("uncertain", []):
        if "UNCERTAIN" not in status.get(rid, set()):
            problems.append(f"{rid} expected UNCERTAIN, got {sorted(status.get(rid, {'(absent)'}))}")
    for rid in exp.get("pass", []):
        st = status.get(rid, set())
        if not st or st - {"PASS", "NOT_APPLICABLE"}:
            problems.append(f"{rid} expected PASS, got {sorted(st or {'(absent)'})}")
    return problems


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("submit")
    s.add_argument("case_id")
    s.add_argument("--wait", action="store_true")
    s.add_argument("--verbose", "-v", action="store_true")
    sub.add_parser("run-all")
    dd = sub.add_parser("decision")
    dd.add_argument("ref")
    a = ap.parse_args(argv)
    cl = IDPClient()
    if a.cmd == "submit":
        c = cl.load_case(a.case_id)
        r = cl.submit(c["application"], wait=a.wait)
        body = r.json()
        if a.verbose:
            print(json.dumps(body, indent=1, ensure_ascii=False, default=str)[:20000])
        else:
            bad = [f"{x['rule_id']}[{x.get('doc_role')}]={x['status']} {x.get('reason') or ''}" for x in body.get("rule_results", [])
                   if x["status"] in ("FAIL", "UNCERTAIN")]
            print(r.status_code, body.get("decision"), body.get("decision_mode"), body.get("status"), f"{body.get('processing_ms')} ms")
            for b in bad:
                print("   ", b[:220])
        print("CHECK:", check(c, body) or "OK")
    elif a.cmd == "run-all":
        manifest = json.loads((TD / "manifest.json").read_text())
        failures = 0
        for m in manifest["cases"]:
            c = cl.load_case(m["case_id"])
            r = cl.submit(c["application"], wait=True)
            body = r.json()
            probs = check(c, body)
            failures += bool(probs)
            print(f"{m['case_id']:<10} {body.get('decision') or r.status_code!s:<8} {body.get('decision_mode') or '':<12} "
                  f"{(body.get('processing_ms') or 0):>8.0f} ms  {'OK' if not probs else 'MISMATCH ' + '; '.join(probs)}")
        print(f"\n{len(manifest['cases']) - failures}/{len(manifest['cases'])} cases as expected")
        return 1 if failures else 0
    elif a.cmd == "decision":
        print(json.dumps(cl.decision(a.ref), indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
