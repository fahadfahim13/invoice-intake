"""Deterministic parsing of what is *printed* on the invoice.

The LLM is asked for the raw printed strings as well as its own interpretation.
These functions re-derive the interpretation in plain code, so a wrong date or a
dropped minus sign from the model is caught instead of trusted.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date
from typing import Optional

# Japanese era -> Gregorian year of era year 1 minus 1.
ERAS = {"令和": 2018, "R": 2018, "平成": 1988, "H": 1988, "昭和": 1925, "S": 1925}

_DATE_PATTERNS = [
    # 2026年1月7日 / 2026/01/18 / 2026-01-18 / 2026.1.18
    re.compile(r"(?P<y>\d{4})\s*[年/\-.]\s*(?P<m>\d{1,2})\s*[月/\-.]\s*(?P<d>\d{1,2})\s*日?"),
    # 令和8年2月5日 / R8.2.5 / 令和元年5月1日
    re.compile(
        r"(?P<era>令和|平成|昭和|R|H|S)\s*(?P<y>\d{1,2}|元)\s*[年.\-/]\s*"
        r"(?P<m>\d{1,2})\s*[月.\-/]\s*(?P<d>\d{1,2})\s*日?"
    ),
]


# One printed amount, nothing else. A leading △/▲/- is a minus (値引き). A trailing "-"
# is the Japanese "no more digits" mark (¥184,800-) and is NOT a minus. Digits must be
# grouped in threes when commas are used, and yen has no decimals, so "1.000",
# "12,34" and "12.5" are refused.
_AMOUNT = re.compile(
    r"(?P<sign>[△▲\-−])?\s*[¥]?\s*"
    r"(?P<digits>\d{1,3}(?:,\d{3})+|\d+)"
    r"\s*円?\s*-?"
)


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "")


def parse_date(raw: Optional[str]) -> Optional[str]:
    """Return ISO YYYY-MM-DD for a printed Japanese date, or None if unparseable."""
    if not raw:
        return None
    text = _nfkc(raw)
    for pattern in _DATE_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        parts = match.groupdict()
        year_text = parts["y"]
        if parts.get("era"):
            era_year = 1 if year_text == "元" else int(year_text)
            year = ERAS[parts["era"]] + era_year
        else:
            year = int(year_text)
        try:
            return date(year, int(parts["m"]), int(parts["d"])).isoformat()
        except ValueError:
            return None
    return None


def parse_amount(raw) -> Optional[int]:
    """Parse a printed yen amount. Handles ¥, commas, full-width digits and △/▲ (minus)."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw) if raw.is_integer() else None
    text = _nfkc(str(raw)).strip()
    match = _AMOUNT.fullmatch(text)
    if not match:
        # Anything unusual ("184,800円(税込)", "1,250 x 2") is not guessed at: None means
        # the field goes to a person.
        return None
    number = int(match.group("digits").replace(",", ""))
    return -number if match.group("sign") else number


def rate_to_tax_code(rate) -> Optional[str]:
    """10 / '10%' / 0.1 -> T10, 8 / '8%' / 0.08 -> T08 (reduced rate)."""
    if rate is None:
        return None
    text = _nfkc(str(rate))
    for noise in ("%", "※", "軽減税率", "軽減", "(", ")", "対象", "税率"):
        text = text.replace(noise, "")
    text = text.strip()
    if text in ("軽", "*"):
        return "T08"
    try:
        value = float(text)
    except ValueError:
        return None
    if value < 1:
        value *= 100
    if abs(value - 10) < 1e-6:
        return "T10"
    if abs(value - 8) < 1e-6:
        return "T08"
    return None


def normalize_name(name: Optional[str]) -> str:
    """Company name key for matching: NFKC, no legal-form words, no spaces."""
    text = _nfkc(name or "")
    for token in ("株式会社", "有限会社", "合同会社", "(株)", "(有)", "㈱", "㈲", "御中", "様"):
        text = text.replace(_nfkc(token), "")
    return re.sub(r"\s+", "", text)


def normalize_reg_no(value: Optional[str]) -> Optional[str]:
    """Qualified-invoice registration number: 'T' + 13 digits."""
    if not value:
        return None
    text = re.sub(r"[^0-9T]", "", _nfkc(value).upper())
    if re.fullmatch(r"T\d{13}", text):
        return text
    if re.fullmatch(r"\d{13}", text):
        return "T" + text
    return None
