"""SDF seed generated from the BRD (Sections 10-13) - coverage and integrity (FR-014, BR-006..BR-009)."""
import json
import sys
from pathlib import Path

import pytest
import yaml

from idp_common.dsl import parse

ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "sdf" / "seed"
from conftest import svc_import

STORE = svc_import("sdf-registry", "app.store")


def load(n):
    return json.loads((SEED / f"{n}.json").read_text(encoding="utf-8"))["items"]


def test_counts_match_brd():
    assert len(load("services")) == 103            # 52 Municipality + 24 TAD + 27 DED (11.1)
    assert len(load("doc_types")) == 115           # 11.2
    assert len(load("parameters")) == 38           # P01-P38
    assert len(load("lists")) == 27                # L01-L27
    assert len(load("global_rules")) == 31         # G01-G31
    assert sum(len(s["documents"]) for s in load("services")) == 515
    by_dept = {}
    for s in load("services"):
        by_dept[s["department"]] = by_dept.get(s["department"], 0) + 1
    assert by_dept == {"Municipality": 52, "TAD": 24, "DED": 27}


def test_every_document_slot_references_a_known_type_and_error_codes_exist():
    types = {d["doc_type_id"] for d in load("doc_types")}
    codes = {e["error_code"] for e in load("error_codes")}
    for s in load("services"):
        for d in s["documents"]:
            assert d["doc_type_id"] in types, (s["service_id"], d)
        for r in s["rules"]:
            assert r["error_code"] in codes, (s["service_id"], r["rule_id"])
            assert r["on_fail"] in ("RETURN", "REJECT", "REFER")


def test_every_error_code_has_bilingual_message():
    for e in load("error_codes"):
        assert e.get("message_en") and e.get("message_ar"), e["error_code"]


def test_derived_conditions_parse():
    for s in load("services"):
        for d in s["documents"]:
            if d.get("condition"):
                parse(d["condition"])


def test_curated_expressions_parse_and_reference_existing_rules():
    services = {s["service_id"]: s for s in load("services")}
    for f in (ROOT / "sdf" / "expressions").glob("*.yaml"):
        y = yaml.safe_load(f.read_text())
        for sid, o in (y.get("services") or {}).items():
            rules = {r["rule_id"] for r in services[sid]["rules"]}
            for rid, expr in o["rules"].items():
                assert rid in rules, rid
                parse(expr)


@pytest.mark.parametrize("name,expect", [
    ("Trade / professional licence", "Trade licence"),
    ("Vehicle / equipment ownership (Mulkiya)", "Mulkiya"),
    ("Site plan / land map (affection plan)", "Site plan"),
])
def test_title_aliases(name, expect):
    doc_type_aliases = STORE.doc_type_aliases
    assert expect in doc_type_aliases(name)


def test_issuer_parenthetical_is_not_a_title():
    doc_type_aliases = STORE.doc_type_aliases
    assert "Urban Planning" not in doc_type_aliases("Demarcation report (Urban Planning)", "UAQ Urban Planning Department")
