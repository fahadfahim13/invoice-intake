"""Match the supplier printed on an invoice to the accounting system's partner master.

Two independent signals:
  1. the qualified-invoice registration number (登録番号, T + 13 digits) - exact key;
  2. the printed company name against name + aliases - normalised exact match.
Both must point to the same partner for an automatic match. If they disagree, or
only one exists, a human decides. A wrong supplier means paying the wrong company,
so this is the one place where "probably right" is not good enough.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .normalize import normalize_name, normalize_reg_no


@dataclass
class PartnerMatch:
    partner_code: Optional[str]
    method: str  # reg_no+name | reg_no_only | name_only | conflict | none
    detail: str


def match_partner(master: list, printed_name: Optional[str], printed_reg_no: Optional[str]) -> PartnerMatch:
    reg = normalize_reg_no(printed_reg_no)
    by_reg = next((p for p in master if p.get("registration_no") == reg), None) if reg else None

    key = normalize_name(printed_name)
    by_name = None
    if key:
        for partner in master:
            names = [partner["name"], *partner.get("aliases", [])]
            if any(normalize_name(n) == key for n in names):
                by_name = partner
                break

    if by_reg and by_name:
        if by_reg["partner_code"] == by_name["partner_code"]:
            return PartnerMatch(by_reg["partner_code"], "reg_no+name",
                                f"{reg} and name '{printed_name}' both match {by_reg['name']}")
        return PartnerMatch(None, "conflict",
                            f"registration no {reg} is {by_reg['name']} but the name '{printed_name}' is {by_name['name']}")
    if by_reg:
        return PartnerMatch(by_reg["partner_code"], "reg_no_only",
                            f"{reg} matches {by_reg['name']}, but printed name '{printed_name}' is not a known name/alias")
    if by_name:
        return PartnerMatch(by_name["partner_code"], "name_only",
                            f"name '{printed_name}' matches {by_name['name']}, but registration no {printed_reg_no!r} does not")
    return PartnerMatch(None, "none",
                        f"'{printed_name}' ({printed_reg_no}) is not in the partner master")
