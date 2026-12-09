"""Checks that decide whether an extraction may be registered without a human.

Each check produces Issues. Severity:
  REVIEW - a person must look before anything is posted
  INFO   - shown to the reviewer, does not block automation
The guiding rule: only auto-register when the document agrees with itself
(arithmetic), with the master data (partner), with the accounting system's own
rules (tax rounding), and with a second independent reading. Any disagreement
goes to a human, together with the reason.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import asdict, dataclass
from typing import Optional

from .extract import Candidate
from .normalize import normalize_reg_no
from .partners import PartnerMatch

REVIEW = "REVIEW"
INFO = "INFO"

TAX_RATES = {"T10": 0.10, "T08": 0.08}


@dataclass
class Issue:
    code: str
    severity: str
    message: str
    field: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


def _fmt(n) -> str:
    return "—" if n is None else f"{n:,}"


def check_completeness(c: Candidate, transcription: dict) -> list:
    issues = []
    if transcription.get("is_invoice") is False:
        issues.append(Issue("NOT_AN_INVOICE", REVIEW, "The model says this document is not an invoice"))
    required = {
        "supplier_name": c.supplier_name,
        "invoice_number": c.invoice_number,
        "issue_date": c.issue_date,
        "due_date": c.due_date,
        "subtotal": c.subtotal,
        "total": c.total,
        "tax_amount": c.tax_amount,
    }
    for name, value in required.items():
        if value in (None, ""):
            issues.append(Issue("MISSING_FIELD", REVIEW, f"{name} could not be read", name))
    if not c.lines:
        issues.append(Issue("NO_LINES", REVIEW, "No line items were read", "lines"))
    if not c.tax_lines:
        issues.append(Issue("NO_TAX_ROWS", REVIEW, "No consumption-tax row was read", "tax"))
    for problem in c.parse_problems:
        issues.append(Issue("PARSE_PROBLEM", REVIEW, problem))
    for name in c.unreadable_fields:
        issues.append(Issue("UNREADABLE", REVIEW, f"The model marked '{name}' as unreadable", name))
    for index, line in enumerate(c.lines):
        if not line["description"]:
            issues.append(Issue("MISSING_FIELD", REVIEW, f"line {index + 1}: no description", "lines"))
    return issues


def check_arithmetic(c: Candidate) -> list:
    """The invoice must agree with itself. Uses only printed numbers."""
    issues = []
    for index, line in enumerate(c.lines):
        q, p, a = line["quantity"], line["unit_price"], line["amount"]
        if q is not None and p is not None and a is not None and q * p != a:
            issues.append(Issue(
                "LINE_MATH", REVIEW,
                f"line {index + 1}: {q} × {_fmt(p)} = {_fmt(q * p)}, but the amount reads {_fmt(a)}",
                "lines"))
        if a is not None and a < 0:
            issues.append(Issue(
                "NEGATIVE_LINE", INFO,
                f"line {index + 1} is a deduction ({_fmt(a)}), e.g. a discount (値引き)", "lines"))

    amounts = [l["amount"] for l in c.lines]
    if c.subtotal is not None and None not in amounts and amounts:
        if sum(amounts) != c.subtotal:
            issues.append(Issue(
                "SUBTOTAL_MISMATCH", REVIEW,
                f"line amounts add up to {_fmt(sum(amounts))}, but 小計 reads {_fmt(c.subtotal)} "
                "(a line may be missing or misread)", "subtotal"))

    tax = c.tax_amount
    if c.subtotal is not None and tax is not None and c.total is not None:
        if c.subtotal + tax != c.total:
            issues.append(Issue(
                "TOTAL_MISMATCH", REVIEW,
                f"小計 {_fmt(c.subtotal)} + 消費税 {_fmt(tax)} = {_fmt(c.subtotal + tax)}, "
                f"but 合計 reads {_fmt(c.total)}. The printed invoice does not add up; "
                "confirm the amount with the supplier before paying", "total"))
    if c.header_total is not None and c.total is not None and c.header_total != c.total:
        issues.append(Issue(
            "HEADER_TOTAL_MISMATCH", REVIEW,
            f"御請求金額 box reads {_fmt(c.header_total)}, but 合計 reads {_fmt(c.total)}", "total"))
    return issues


def check_tax_rules(c: Candidate) -> list:
    """The accounting API recomputes tax per tax code on that code's subtotal, rounded
    down. If the supplier rounded differently, the API will refuse the entry, and we
    must not 'fix' the supplier's numbers silently."""
    issues = []
    by_code = {}
    for line in c.lines:
        if line["amount"] is None or line["tax_code"] is None:
            return issues  # already reported as a parse problem
        by_code[line["tax_code"]] = by_code.get(line["tax_code"], 0) + line["amount"]

    printed = {}
    for row in c.tax_lines:
        if row["tax_code"] is None:
            issues.append(Issue("UNKNOWN_TAX_RATE", REVIEW,
                                f"tax rate {row['rate_printed']!r} is not 10% or 8%", "tax"))
            continue
        printed[row["tax_code"]] = row

    for code, base in by_code.items():
        expected_tax = math.floor(base * TAX_RATES[code])
        row = printed.get(code)
        if row is None:
            issues.append(Issue("TAX_ROW_MISSING", REVIEW,
                                f"lines carry {code} ({_fmt(base)}) but no matching 消費税 row was read", "tax"))
            continue
        if row["base"] is not None and row["base"] != base:
            issues.append(Issue("TAX_BASE_MISMATCH", REVIEW,
                                f"{code}: lines add up to {_fmt(base)}, but the 対象 printed is {_fmt(row['base'])}",
                                "tax"))
        if row["tax"] is not None and row["tax"] != expected_tax:
            issues.append(Issue("TAX_ROUNDING", REVIEW,
                                f"{code}: accounting system computes floor({_fmt(base)} × {TAX_RATES[code]:.0%}) "
                                f"= {_fmt(expected_tax)}, invoice prints {_fmt(row['tax'])}", "tax"))
    for code in printed:
        if code not in by_code:
            issues.append(Issue("TAX_ROW_UNUSED", REVIEW,
                                f"invoice prints a {code} tax row but no line was assigned {code}", "tax"))
    return issues


def check_addressee(c: Candidate, customer_name: str) -> list:
    """An invoice addressed to another company (misdirected mail, or a group company)
    must not be booked as ours."""
    if not c.addressee:
        return [Issue("ADDRESSEE_UNREAD", REVIEW, "could not read who the invoice is addressed to (御中)")]
    if unicodedata.normalize("NFKC", customer_name) not in unicodedata.normalize("NFKC", c.addressee):
        return [Issue("NOT_ADDRESSED_TO_US", REVIEW,
                      f"invoice is addressed to '{c.addressee}', not {customer_name}")]
    return []


def check_bank(c: Candidate, previous_bank: Optional[str], previous_file: Optional[str]) -> list:
    """Bank-detail changes are the classic invoice-fraud signal. The accounting API does
    not take bank details, but payments are made from them, so a change is shown."""
    if not c.bank_account:
        return [Issue("BANK_UNREAD", INFO, "no お振込先 line was read")]
    if previous_bank and _digits(previous_bank) != _digits(c.bank_account):
        return [Issue("BANK_CHANGED", REVIEW,
                      f"お振込先 '{c.bank_account}' differs from this supplier's previous invoice "
                      f"{previous_file} ('{previous_bank}'). Confirm by phone with a known contact")]
    return []


def check_dates(c: Candidate) -> list:
    issues = []
    if c.issue_date and c.due_date and c.due_date < c.issue_date:
        issues.append(Issue("DUE_BEFORE_ISSUE", REVIEW,
                            f"due date {c.due_date} is before issue date {c.issue_date}", "due_date"))
    return issues


def check_partner(match: PartnerMatch) -> list:
    if match.method == "reg_no+name":
        return []
    if match.method == "none":
        return [Issue("PARTNER_NOT_IN_MASTER", REVIEW,
                      f"{match.detail}. Someone must register this supplier in the accounting "
                      "system (and confirm it is a real, approved supplier) first", "partner")]
    if match.method == "conflict":
        return [Issue("PARTNER_CONFLICT", REVIEW, match.detail, "partner")]
    return [Issue("PARTNER_WEAK_MATCH", REVIEW, match.detail, "partner")]


def check_handwriting(c: Candidate) -> list:
    issues = []
    for mark in c.handwritten_marks:
        text = mark.get("text", "")
        affected = mark.get("affected_field") or "none"
        if mark.get("kind") == "field_correction" or affected not in ("none", "other"):
            issues.append(Issue(
                "HANDWRITTEN_CORRECTION", REVIEW,
                f"handwritten '{text}' near {mark.get('near')!r} may change {affected} "
                f"to {mark.get('proposed_value')!r}. Printed value was kept; a person must "
                "confirm the change with the supplier", affected))
        else:
            issues.append(Issue("HANDWRITTEN_NOTE", INFO,
                                f"handwritten {mark.get('kind')}: '{text}' (not used as data)"))
    return issues


def _digits(text: str) -> str:
    return re.sub(r"\D", "", unicodedata.normalize("NFKC", text or ""))


def check_text_layer(c: Candidate, text_layer: str) -> list:
    """For PDFs with a real text layer, every number the model read must exist in it."""
    if not text_layer:
        return []
    issues = []
    layer = unicodedata.normalize("NFKC", text_layer)
    flat = layer.replace(",", "")

    def has_token(value: str, haystack: str) -> bool:
        return re.search(r"(?<![0-9A-Za-z-])" + re.escape(value) + r"(?![0-9A-Za-z-])", haystack) is not None

    if c.invoice_number and not has_token(c.invoice_number, layer):
        issues.append(Issue("TEXT_LAYER_DISAGREES", REVIEW,
                            f"invoice number {c.invoice_number!r} is not in the PDF text layer", "invoice_number"))
    reg = normalize_reg_no(c.supplier_registration_no)
    if reg and not has_token(reg, layer):
        issues.append(Issue("TEXT_LAYER_DISAGREES", REVIEW,
                            f"registration no {reg} is not in the PDF text layer", "partner"))
    numbers = [("subtotal", c.subtotal), ("total", c.total)]
    numbers += [(f"{t['rate_printed']} tax", t["tax"]) for t in c.tax_lines]
    numbers += [(f"line {i + 1} amount", l["amount"]) for i, l in enumerate(c.lines)]
    for label, value in numbers:
        if value is None:
            continue
        if not has_token(str(abs(value)), flat):
            issues.append(Issue("TEXT_LAYER_DISAGREES", REVIEW,
                                f"{label} {_fmt(value)} does not appear in the PDF text layer", "lines"))
    return issues


def check_second_opinion(primary: Candidate, second: Optional[Candidate], second_model: str) -> list:
    """A second model from a different family reads the same image. Fields that decide
    *who* gets paid, *how much* and *when* must agree."""
    if second is None:
        return []
    # A second reading with no lines or no total is a failed call, not evidence. The
    # deterministic checks above still guard the entry; we just say the check was skipped.
    if not second.lines or second.total is None:
        return [Issue("SECOND_READ_UNUSABLE", REVIEW,
                      f"{second_model} returned an incomplete reading, so nothing was "
                      "confirmed by a second reader")]
    issues = []
    pairs = {
        "supplier registration no": (normalize_reg_no(primary.supplier_registration_no),
                                     normalize_reg_no(second.supplier_registration_no)),
        "invoice_number": (primary.invoice_number, second.invoice_number),
        "issue_date": (primary.issue_date, second.issue_date),
        "due_date": (primary.due_date, second.due_date),
        "subtotal": (primary.subtotal, second.subtotal),
        "total": (primary.total, second.total),
        "tax": (primary.tax_amount, second.tax_amount),
        "line count": (len(primary.lines), len(second.lines)),
    }
    not_read = [name for name, (a, b) in pairs.items() if b is None and a is not None]
    if not_read:
        # Not a conflict, but then that field rests on one model only: a person confirms it.
        issues.append(Issue("SECOND_READ_PARTIAL", REVIEW,
                            f"{second_model} could not read: {', '.join(not_read)}; "
                            "these fields are confirmed by one model only"))
    for name, (a, b) in pairs.items():
        if b is not None and a != b:
            issues.append(Issue("MODELS_DISAGREE", REVIEW,
                                f"{name}: primary read {a!r}, {second_model} read {b!r}", name))
    # Compare line amounts as a multiset: models sometimes list rows in a different
    # order, which does not change what gets paid.
    a_amounts = sorted(l["amount"] for l in primary.lines if l["amount"] is not None)
    b_amounts = sorted(l["amount"] for l in second.lines if l["amount"] is not None)
    if len(primary.lines) == len(second.lines) and a_amounts != b_amounts:
        issues.append(Issue("MODELS_DISAGREE", REVIEW,
                            f"line amounts differ: {a_amounts} vs {b_amounts}", "lines"))

    # Handwriting: only an explicit correction counts. The second model is noisier here
    # (it labels printed lines as handwriting), so its claim alone sends the document to
    # review only when it names a correction the primary did not see.
    def corrections(c):
        return [m for m in c.handwritten_marks if m.get("kind") == "field_correction"]
    p_fields = {m.get("affected_field") for m in corrections(primary)}
    s_fields = {m.get("affected_field") for m in corrections(second)}
    if p_fields and s_fields and p_fields != s_fields:
        issues.append(Issue("MODELS_DISAGREE", REVIEW,
                            "the models read the handwriting differently: primary says it changes "
                            f"{sorted(p_fields)}, {second_model} says {sorted(s_fields)}. Read it on the image"))
    if corrections(second) and not corrections(primary):
        issues.append(Issue("MODELS_DISAGREE", REVIEW,
                            f"{second_model} saw a handwritten correction the primary model did not: "
                            + "; ".join(m.get("text", "") for m in corrections(second))))
    return issues


def build_payload(c: Candidate, partner_code: Optional[str]) -> dict:
    return {
        "partner_code": partner_code,
        "invoice_number": c.invoice_number,
        "issue_date": c.issue_date,
        "due_date": c.due_date,
        "currency": "JPY",
        "lines": [dict(l) for l in c.lines],
        "subtotal": c.subtotal,
        "tax_amount": c.tax_amount,
        "total_amount": c.total,
    }
