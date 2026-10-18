"""Rule expression language (BRD 10.5) - parser, three-valued logic, confidence and evidence (TC-007, TC-009)."""
import datetime as dt

import pytest

from idp_common.dsl import ParseError, evaluate_rule, parse, referenced_symbols
from idp_common.dsl.evaluator import DocFile, DocView, EvalContext, FieldVal, RegisterUnavailable
from idp_common.validators import eid_with_check_digit

EID = eid_with_check_digit("78419851234567")


def ctx(**over) -> EvalContext:
    veh = DocFile("A1", "VEHICLE_OWNERSHIP", "DT-VEH-OWN", fields={
        "vehicle_type": FieldVal("Heavy Truck", 0.95), "plate_no": FieldVal("UAQ 41235", 0.93),
        "owner_name": FieldVal("Al Noor Transport LLC", 0.92), "owner_id_or_tl": FieldVal("UAQ-TL-100245", 0.9),
        "expiry_date": FieldVal("2027-03-31", 0.96)})
    eid = DocFile("A2", "APPLICANT_EID", "DT-EID", fields={
        "id_number": FieldVal(EID, 0.97), "name_en": FieldVal("Mohammed Ali Al Mansoori", 0.95),
        "date_of_birth": FieldVal("1985-04-12", 0.95), "nationality": FieldVal("UAE", 0.95)})
    low = DocFile("A3", "PROJECT_LETTER", "DT-PROJECT-LETTER", fields={"area_m2": FieldVal(92, 0.40)})
    c = EvalContext(
        app={"vehicle_plate": "UAQ-41235", "built_up_area_m2": 92, "start_date": "2026-11-20", "end_date": "2026-11-22",
             "booking_period_months": "6", "applicant": {"type": "Establishment", "emirates_id": EID, "name_en": "Mohammed Ali Al Mansoori",
                                                         "trade_license_no": "UAQ-TL-100245", "establishment_name": "Al Noor Transport"}},
        submission_date=dt.date(2026, 10, 15),
        params={"P19": 100, "P24": 21, "P37": 14, "BP02_MAX_AREA_M2": 100},
        lists={"L14": ["heavy truck", "trailer", "tipper", "tanker"], "L17": ["casino", "alcohol"]},
        docs={"VEHICLE_OWNERSHIP": DocView("VEHICLE_OWNERSHIP", [veh]), "APPLICANT_EID": DocView("APPLICANT_EID", [eid]),
              "PROJECT_LETTER": DocView("PROJECT_LETTER", [low])})
    for k, v in over.items():
        setattr(c, k, v)
    return c


async def status(expr, c=None, thr=0.85):
    return (await evaluate_rule(expr, c or ctx(), threshold=thr)).status


def test_parse_precedence_and_ast():
    ast = parse("NOT a == 1 AND b IN [1, 2] OR c -> d")
    assert ast[0] == "imply"
    assert parse("x NOT IN L14")[1] == "NOT IN"
    assert parse("doc('X').f.lower()")[0] == "call"  # method-call sugar


@pytest.mark.parametrize("bad", ["", "a ==", "(a", "doc('X'", "a $ b"])
def test_parse_errors(bad):
    with pytest.raises(ParseError):
        parse(bad)


def test_referenced_symbols():
    s = referenced_symbols(parse("doc('SITE_PLAN').plot_no == app.plot_no AND x IN L14 AND y <= P19"))
    assert s["docs"] == {"SITE_PLAN"} and "plot_no" in s["app"] and s["lists"] == {"L14"} and s["params"] == {"P19"}


async def test_list_membership_fuzzy():
    assert await status("doc('VEHICLE_OWNERSHIP').vehicle_type IN L14") == "PASS"
    assert await status("doc('VEHICLE_OWNERSHIP').vehicle_type NOT IN L14") == "FAIL"


async def test_plate_normalisation_equality():
    assert await status("doc('VEHICLE_OWNERSHIP').plate_no == app.vehicle_plate") == "PASS"


async def test_owner_matches_by_licence_number():
    assert await status("owner_matches(doc('VEHICLE_OWNERSHIP'), app.applicant)") == "PASS"


async def test_id_exact_and_name_match():
    assert await status("id_exact(doc('APPLICANT_EID'), app.applicant)") == "PASS"
    assert await status("name_match(doc('APPLICANT_EID'), app.applicant)") == "PASS"


async def test_missing_document_is_not_applicable():
    out = await evaluate_rule("doc('NOPE').x == 1", ctx())
    assert out.status == "NOT_APPLICABLE" and out.reason.startswith("missing_document")


async def test_implication_premise_false_is_not_applicable():
    assert await status("exists(doc('NOPE')) -> doc('NOPE').x == 1") == "NOT_APPLICABLE"


async def test_low_confidence_evidence_is_uncertain():
    # P02: nothing is approved (or failed) on evidence below the threshold
    assert await status("doc('PROJECT_LETTER').area_m2 <= P19") == "UNCERTAIN"
    assert await status("doc('PROJECT_LETTER').area_m2 <= P19", thr=0.3) == "PASS"


async def test_missing_app_field_unknown():
    out = await evaluate_rule("app.nope == 1", ctx())
    assert out.status == "UNCERTAIN" and out.reason.startswith("app_field_missing")


async def test_three_valued_and_or():
    # FALSE AND unknown -> FALSE ; TRUE OR unknown -> TRUE
    assert await status("app.built_up_area_m2 > 1000 AND app.nope == 1") == "FAIL"
    assert await status("app.built_up_area_m2 < 1000 OR app.nope == 1") == "PASS"


async def test_numeric_and_date_functions():
    assert await status("within_pct(app.built_up_area_m2, 92.5, 1)") == "PASS"
    assert await status("age(doc('APPLICANT_EID').date_of_birth) >= P24") == "PASS"
    assert await status("days_between(submission_date, app.start_date) >= P37") == "PASS"
    assert await status("covers('2026-11-19', '2026-11-23', app.start_date, app.end_date)") == "PASS"
    assert await status("covers('2026-11-19', '2026-11-21', app.start_date, app.end_date)") == "FAIL"
    assert await status("number(app.booking_period_months) IN [3, 6, 9, 12]") == "PASS"
    assert await status("doc('VEHICLE_OWNERSHIP').expiry_date >= submission_date") == "PASS"


async def test_blocklist_and_contains():
    assert await status("has_blocked_word('Lucky Casino Crafts', L17)") == "PASS"
    assert await status("NOT has_blocked_word('Sara Handmade Gifts', L17)") == "PASS"


async def test_register_lookup_found_missing_unavailable():
    async def reg(name, key):
        if name == "down":
            raise RegisterUnavailable("timeout")
        return {"status": "active"} if key == "BP-1" else None

    c = ctx(register=reg)
    assert await status("register('permits', 'BP-1').status == 'active'", c) == "PASS"
    assert await status("register('permits', 'BP-X').status == 'active'", c) == "FAIL"  # not found -> null -> FAIL
    assert await status("register_exists('permits', 'BP-X')", c) == "FAIL"
    assert await status("register('down', 'BP-1').status == 'active'", c) == "UNCERTAIN"  # R-06 degrade to REFER


async def test_llm_check_inconclusive_is_uncertain():
    async def llm(task, payload):
        return {"result": None, "confidence": 0, "reason": "mock"}

    assert await status("mentions(doc('VEHICLE_OWNERSHIP'), 'completion certificate 100%')", ctx(llm=llm)) == "UNCERTAIN"


async def test_evidence_contains_field_location():
    out = await evaluate_rule("doc('VEHICLE_OWNERSHIP').vehicle_type IN L14", ctx())
    e = out.evidence[0]
    assert e["doc_role"] == "VEHICLE_OWNERSHIP" and e["field"] == "vehicle_type" and e["value"] == "Heavy Truck"
