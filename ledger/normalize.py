"""Deterministic normalisation of dates, amounts and text.

Used by the Source Validator (does a passage support a value?), the Fact Ledger
(is a reviewer's correction supported?) and the Conflict and Gap Detector
(do two values differ after normalisation?). The model never does any of this.
"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import List, Optional

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_MONTH_RE = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
_DATE_PATTERNS = [
    ("iso", re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")),
    ("us", re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})\b")),
    ("mdy", re.compile(rf"\b({_MONTH_RE})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I)),
    ("dmy", re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_RE})\.?,?\s+(\d{{4}})\b", re.I)),
]
DATE_FRAGMENT = "|".join(p.pattern for _, p in _DATE_PATTERNS)


def _mk(y: int, m: int, d: int) -> Optional[str]:
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def find_dates(text: str) -> List[str]:
    """All valid dates in `text`, as ISO strings, in order of appearance.

    Slash dates are read US-style (MM/DD/YYYY); two-digit years mean 20YY.
    """
    hits = []
    for kind, pat in _DATE_PATTERNS:
        for m in pat.finditer(text):
            g = m.groups()
            if kind == "iso":
                iso = _mk(int(g[0]), int(g[1]), int(g[2]))
            elif kind == "us":
                year = int(g[2]) + (2000 if len(g[2]) == 2 else 0)
                iso = _mk(year, int(g[0]), int(g[1]))
            elif kind == "mdy":
                iso = _mk(int(g[2]), _MONTHS[g[0][:3].lower()], int(g[1]))
            else:
                iso = _mk(int(g[2]), _MONTHS[g[1][:3].lower()], int(g[0]))
            if iso:
                hits.append((m.start(), iso))
    hits.sort()
    return [iso for _, iso in hits]


def parse_date(text: str) -> Optional[str]:
    found = find_dates(text)
    return found[0] if found else None


_AMOUNT_PATTERNS = [
    re.compile(r"\$\s?(\d[\d,]*(?:\.\d{1,2})?)"),
    re.compile(r"\bUSD\s?(\d[\d,]*(?:\.\d{1,2})?)", re.I),
    re.compile(r"(?<![\d$,.])(\d[\d,]*\.\d{2})(?![\d])"),
]


def _to_amount(raw: str) -> Optional[str]:
    try:
        value = Decimal(raw.replace(",", ""))
    except InvalidOperation:
        return None
    if value < 0:
        return None
    return f"{value.quantize(Decimal('0.01')):.2f}"


def find_amounts(text: str) -> List[str]:
    hits = []
    for pat in _AMOUNT_PATTERNS:
        for m in pat.finditer(text):
            amt = _to_amount(m.group(1))
            if amt:
                hits.append((m.start(), amt))
    hits.sort()
    seen, out = set(), []
    for _, amt in hits:
        if amt not in seen:
            seen.add(amt)
            out.append(amt)
    return out


def parse_amount(text: str) -> Optional[str]:
    found = find_amounts(text)
    if found:
        return found[0]
    return _to_amount(re.sub(r"[^\d.,]", "", text)) if re.search(r"\d", text) else None


def norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def norm_text(text: str) -> str:
    """Case-folded, whitespace-collapsed, edge-punctuation-stripped comparison key."""
    return norm_ws(text).casefold().strip(" .,;:-_/\\()[]'\"")


def canonical_value(field_type: str, value: str) -> Optional[str]:
    """The form in which a value is stored, or None if it cannot be made valid."""
    value = norm_ws(value)
    if not value:
        return None
    if field_type in ("date", "follow_up"):
        found = find_dates(value)
        return found[0] if len(found) == 1 else None
    if field_type == "amount":
        if re.fullmatch(r"(?:\$|USD)?\s*\d[\d,]*(?:\.\d{1,2})?", value, re.I):  # e.g. a reviewer types 1250
            return _to_amount(re.sub(r"[^\d.,]", "", value))
        found = find_amounts(value)
        return found[0] if len(found) == 1 else None
    return value


def norm_value(field_type: str, value: str) -> str:
    """Comparison key: two values are 'the same' iff their keys are equal."""
    canon = canonical_value(field_type, value)
    if field_type in ("date", "follow_up", "amount"):
        return canon or ""
    return norm_text(value)


def supports(field_type: str, value: str, passage: str) -> bool:
    """Does `passage` actually contain `value` (after normalisation)?"""
    canon = canonical_value(field_type, value)
    if canon is None:
        return False
    if field_type in ("date", "follow_up"):
        return canon in find_dates(passage)
    if field_type == "amount":
        return canon in find_amounts(passage)
    needle = norm_text(canon)
    return len(needle) >= 2 and needle in norm_text(passage)
