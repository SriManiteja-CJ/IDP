"""Deterministic validators referenced by the SDF (11.3 notes): Emirates ID (format + Luhn),
ICAO 9303 MRZ check digits, IBAN (ISO 13616 mod-97), and robust date parsing."""
from __future__ import annotations

import datetime as dt
import re

EID_RX = re.compile(r"^784-?\d{4}-?\d{7}-?\d$")


def luhn_ok(digits: str) -> bool:
    d = [int(c) for c in digits if c.isdigit()]
    if not d:
        return False
    total = 0
    for i, n in enumerate(reversed(d)):
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def eid_valid(value: str | None) -> bool:
    if not value:
        return False
    v = value.strip()
    return bool(EID_RX.match(v)) and luhn_ok(v)


def format_eid(digits: str) -> str:
    d = re.sub(r"\D", "", digits)
    return f"{d[:3]}-{d[3:7]}-{d[7:14]}-{d[14:]}" if len(d) == 15 else digits


def eid_with_check_digit(first14: str) -> str:
    """Utility for test data: append the Luhn check digit to 14 digits."""
    for c in range(10):
        cand = first14 + str(c)
        if luhn_ok(cand):
            return format_eid(cand)
    raise ValueError("no check digit")


_MRZ_W = (7, 3, 1)


def mrz_char_value(c: str) -> int:
    if c.isdigit():
        return int(c)
    if c.isalpha():
        return ord(c.upper()) - 55
    return 0  # '<'


def mrz_check_digit(field: str) -> int:
    return sum(mrz_char_value(c) * _MRZ_W[i % 3] for i, c in enumerate(field)) % 10


def mrz_td3_valid(line2: str) -> dict:
    """Validate a TD3 (passport) second MRZ line; returns per-field check results."""
    l2 = line2.strip().replace(" ", "")
    if len(l2) != 44:
        return {"valid": False, "reason": "length"}
    res = {
        "passport_no": mrz_check_digit(l2[0:9]) == int(l2[9]) if l2[9].isdigit() else False,
        "date_of_birth": mrz_check_digit(l2[13:19]) == int(l2[19]) if l2[19].isdigit() else False,
        "expiry_date": mrz_check_digit(l2[21:27]) == int(l2[27]) if l2[27].isdigit() else False,
    }
    composite = l2[0:10] + l2[13:20] + l2[21:43]
    res["composite"] = mrz_check_digit(composite) == int(l2[43]) if l2[43].isdigit() else False
    res["valid"] = all(res.values())
    return res


def iban_valid(value: str | None, country: str | None = "AE") -> bool:
    if not value:
        return False
    v = re.sub(r"\s", "", value).upper()
    if country == "AE" and (len(v) != 23 or not v.startswith("AE")):
        return False
    if not re.match(r"^[A-Z]{2}\d{2}[A-Z0-9]{10,30}$", v):
        return False
    r = v[4:] + v[:4]
    num = "".join(str(int(c, 36)) for c in r)
    return int(num) % 97 == 1


DATE_FORMATS = (
    "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d", "%d %b %Y", "%d %B %Y", "%b %d, %Y",
    "%B %d, %Y", "%d-%b-%Y", "%d/%m/%y", "%Y%m%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%SZ",
)
AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def parse_date(value) -> dt.date | None:
    if value is None or value == "":
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    s = str(value).strip().translate(AR_DIGITS)
    s = re.sub(r"\s+", " ", s)
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    for f in DATE_FORMATS:
        try:
            return dt.datetime.strptime(s, f).date()
        except ValueError:
            continue
    m = re.search(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", s)
    if m:
        try:
            return dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    m = re.search(r"(\d{4})[/.-](\d{1,2})[/.-](\d{1,2})", s)
    if m:
        try:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    return None


def parse_number(value) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).translate(AR_DIGITS)
    m = re.search(r"-?\d[\d,]*(\.\d+)?", s)
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def years_between(d1: dt.date, d2: dt.date) -> int:
    y = d2.year - d1.year
    if (d2.month, d2.day) < (d1.month, d1.day):
        y -= 1
    return y


def months_between(d1: dt.date, d2: dt.date) -> float:
    return (d2.year - d1.year) * 12 + (d2.month - d1.month) + (d2.day - d1.day) / 30.0
