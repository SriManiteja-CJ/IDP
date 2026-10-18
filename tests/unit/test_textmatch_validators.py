"""Bilingual name matching (G25/G26, P04/P05) and deterministic validators (11.3 notes)."""
import datetime as dt

import pytest

from idp_common.textmatch import fuzzy_in, match_status, name_similarity, normalise
from idp_common.validators import eid_valid, eid_with_check_digit, iban_valid, mrz_check_digit, mrz_td3_valid, parse_date, parse_number


@pytest.mark.parametrize("a,b", [
    ("Mohammed Ali Al Mansoori", "محمد علي المنصوري"),
    ("Mohamed Ali Almansoori", "Mohammed Ali Al Mansoori"),
    ("MUHAMMAD ALI AL-MANSOORI", "Mohammed Ali Al Mansoori"),
    ("Khalid Saeed Al Ketbi", "Khaled Said Al Ketbi"),
    ("Al Noor Transport LLC", "AL NOOR TRANSPORT L.L.C"),
])
def test_names_match_across_scripts_and_romanisation(a, b):
    assert match_status(name_similarity(a, b, strip_legal=True)) == "MATCH"


def test_different_people_do_not_match():
    assert match_status(name_similarity("Fatima Hassan Al Shamsi", "Ahmed Yousef Khan")) == "MISMATCH"


def test_grey_band():
    s = name_similarity("Al Noor Transport LLC", "Al Nour Trucking Transport", strip_legal=True)
    assert 0.5 < s < 0.95


def test_licence_spelling_normalised():
    assert normalise("Trade Licence") == normalise("Trade License")


def test_fuzzy_in_list():
    assert fuzzy_in("Heavy truck (6x4)", ["heavy truck", "trailer"])[0]
    assert not fuzzy_in("Saloon car", ["heavy truck", "trailer", "tipper"])[0]


def test_emirates_id_luhn():
    good = eid_with_check_digit("78419851234567")
    assert eid_valid(good)
    bad = good[:-1] + str((int(good[-1]) + 1) % 10)
    assert not eid_valid(bad)
    assert not eid_valid("123-4567-1234567-1")


def test_mrz_check_digits():
    assert mrz_check_digit("L898902C3") == 6
    line2 = "L898902C36UTO7408122F1204159ZE184226B<<<<<10"
    assert mrz_td3_valid(line2)["valid"]


def test_iban():
    assert iban_valid("AE070331234567890123456")
    assert not iban_valid("AE070331234567890123457")
    assert not iban_valid("GB82WEST12345698765432")  # not a UAE IBAN


@pytest.mark.parametrize("s,expected", [("2026-10-15", dt.date(2026, 10, 15)), ("15/10/2026", dt.date(2026, 10, 15)),
                                        ("15 Oct 2026", dt.date(2026, 10, 15)), ("١٥/١٠/٢٠٢٦", dt.date(2026, 10, 15))])
def test_dates(s, expected):
    assert parse_date(s) == expected


def test_numbers():
    assert parse_number("AED 45,000.50") == 45000.5
    assert parse_number("5000 gallons") == 5000
