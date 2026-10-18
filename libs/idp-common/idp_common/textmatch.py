"""Bilingual (Arabic / English), transliteration-aware name matching (BRD 10.5: name_match, name_sim).

Approach:
  1. normalise Arabic (diacritics, tatweel, alef / yaa / taa-marbuta variants) and Latin text;
  2. transliterate Arabic to a Latin skeleton so that 'محمد' and 'Mohammed' compare;
  3. collapse common romanisation variants (mohamed/muhammad, al-/el-, ou/u, ee/i ...);
  4. score = max(token-set Jaro-Winkler, sorted-token ratio, skeleton ratio).
Thresholds P04 (match) and P05 (grey band) are applied by the caller.
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

AR_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ]")
AR_RX = re.compile(r"[؀-ۿ]")

AR_TO_LAT = {
    "ا": "a", "أ": "a", "إ": "i", "آ": "a", "ب": "b", "ت": "t", "ث": "th", "ج": "j", "ح": "h", "خ": "kh",
    "د": "d", "ذ": "dh", "ر": "r", "ز": "z", "س": "s", "ش": "sh", "ص": "s", "ض": "d", "ط": "t", "ظ": "z",
    "ع": "", "غ": "gh", "ف": "f", "ق": "q", "ك": "k", "ل": "l", "م": "m", "ن": "n", "ه": "h", "و": "w",
    "ي": "y", "ى": "a", "ة": "a", "ء": "", "ؤ": "", "ئ": "", " ": " ",
}

# romanisation variants -> canonical skeleton tokens
VARIANTS = [
    (r"\blicence\b", "license"),
    (r"\blicences\b", "licenses"),
    (r"\b(mohammed|mohammad|mohamed|mohamad|muhammed|muhammad|mohd|mhd|mohmmad|muhamad)\b", "mhmd"),
    (r"\b(ahmed|ahmad)\b", "ahmd"),
    (r"\b(abdul|abdel|abd al|abd el|abdal|abdelal)\s*", "abd"),
    (r"\b(al|el|ul)[\s-]+", "al"),
    (r"\b(bin|ben|ibn|bn)\b", "bin"),
    (r"\b(bint|bent)\b", "bint"),
    (r"\b(saeed|said|saied|sayed|sayyid|saeid)\b", "sid"),
    (r"\b(khaled|khalid)\b", "khld"),
    (r"\b(yousef|youssef|yusuf|yousuf|yosef)\b", "ysf"),
    (r"\b(hussain|hussein|husain|hosain|hossain)\b", "hsn"),
    (r"\b(fatima|fatma|fatimah)\b", "ftma"),
    (r"\b(aisha|ayesha|aysha|aicha)\b", "aisha"),
    (r"\b(ali|aly)\b", "ali"),
    (r"\b(omar|umar|omer)\b", "omr"),
    (r"\b(rashed|rashid)\b", "rshd"),
    (r"\b(majid|majed|maged)\b", "mjd"),
    (r"\b(sultan|soltan)\b", "sltn"),
]

LEGAL_SUFFIXES = re.compile(
    r"\b(llc|l\.l\.c|est|establishment|co|company|trading|tr|fze|fzc|fz-llc|sole proprietorship|ltd|limited|"
    r"مؤسسة|شركة|ذ\.م\.م|ذم م|للتجارة|ش\.ذ\.م\.م)\b\.?",
    re.I,
)


def normalise_ar(s: str) -> str:
    s = AR_DIACRITICS.sub("", s)
    s = re.sub("[إأآٱ]", "ا", s)
    s = s.replace("ى", "ي").replace("ة", "ه").replace("ؤ", "و").replace("ئ", "ي")
    return s


def transliterate(s: str) -> str:
    out = []
    for ch in normalise_ar(s):
        out.append(AR_TO_LAT.get(ch, ch))
    t = "".join(out)
    # 'al' article glued to the next word in Arabic
    t = re.sub(r"\bal(?=[a-z]{3,})", "al ", t)
    return t


def normalise(s: str | None, strip_legal: bool = False) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", str(s))
    if AR_RX.search(s):
        s = transliterate(s)
    s = s.lower()
    if strip_legal:
        s = LEGAL_SUFFIXES.sub(" ", s)
    s = re.sub(r"[^a-z0-9\s-]", " ", s)
    for rx, rep in VARIANTS:
        s = re.sub(rx, rep + " ", s)
    s = re.sub(r"(.)\1+", r"\1", s)  # double letters
    s = s.replace("ou", "u").replace("ee", "i").replace("oo", "u").replace("-", " ")
    return re.sub(r"\s+", " ", s).strip()


def skeleton(s: str) -> str:
    """Consonant skeleton - robust to vowel choices in romanisation."""
    return re.sub(r"[aeiouy\s]", "", s)


def jaro_winkler(a: str, b: str) -> float:
    if a == b:
        return 1.0
    la, lb = len(a), len(b)
    if not la or not lb:
        return 0.0
    md = max(la, lb) // 2 - 1
    am = [False] * la
    bm = [False] * lb
    m = 0
    for i in range(la):
        lo, hi = max(0, i - md), min(i + md + 1, lb)
        for j in range(lo, hi):
            if not bm[j] and a[i] == b[j]:
                am[i] = bm[j] = True
                m += 1
                break
    if not m:
        return 0.0
    t = 0
    k = 0
    for i in range(la):
        if am[i]:
            while not bm[k]:
                k += 1
            if a[i] != b[k]:
                t += 1
            k += 1
    jaro = (m / la + m / lb + (m - t / 2) / m) / 3
    p = 0
    for x, y in zip(a[:4], b[:4]):
        if x != y:
            break
        p += 1
    return jaro + p * 0.1 * (1 - jaro)


def _token_set_score(ta: list[str], tb: list[str]) -> float:
    if not ta or not tb:
        return 0.0
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    total = 0.0
    used: set[int] = set()
    for t in short:
        best, bi = 0.0, -1
        for i, u in enumerate(long_):
            if i in used:
                continue
            sc = jaro_winkler(t, u)
            if sc > best:
                best, bi = sc, i
        if bi >= 0:
            used.add(bi)
        total += best
    coverage = total / len(short)
    # penalise when the shorter name is much shorter (e.g. 1 token vs 4)
    ratio = len(short) / len(long_)
    return coverage * (0.85 + 0.15 * ratio)


def name_similarity(a: str | None, b: str | None, strip_legal: bool = False) -> float:
    na, nb = normalise(a, strip_legal), normalise(b, strip_legal)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ta, tb = na.split(), nb.split()
    s1 = _token_set_score(ta, tb)
    s2 = SequenceMatcher(None, " ".join(sorted(ta)), " ".join(sorted(tb))).ratio()
    s3 = SequenceMatcher(None, skeleton(na), skeleton(nb)).ratio()
    return round(max(s1, s2, s3 * 0.97), 4)


def match_status(score: float, match_min: float = 0.90, grey_min: float = 0.75) -> str:
    """MATCH | GREY | MISMATCH per P04 / P05."""
    if score >= match_min:
        return "MATCH"
    if score >= grey_min:
        return "GREY"
    return "MISMATCH"


def norm_id(s: str | None) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", str(s or "")).upper()


def fuzzy_in(value: str | None, options: list[str], threshold: float = 0.82) -> tuple[bool, float, str | None]:
    """Is value (or any token phrase in it) one of the options? Returns (hit, score, matched_option)."""
    if value is None:
        return (False, 0.0, None)
    v = normalise(str(value))
    best, opt = 0.0, None
    for o in options:
        no = normalise(o)
        if not no:
            continue
        if no in v or v in no:
            sc = 1.0
        else:
            sc = max(jaro_winkler(v, no), SequenceMatcher(None, v, no).ratio())
        if sc > best:
            best, opt = sc, o
    return (best >= threshold, round(best, 4), opt)
