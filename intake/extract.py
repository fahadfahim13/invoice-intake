"""Turn an invoice file into (a) a transcription from the model and (b) a candidate
accounting entry derived from it in code.

Design rule: the model *transcribes* (strings exactly as printed, including ¥, commas,
△ and era dates). Code *interprets* (integers, ISO dates, tax codes). Arithmetic and
date conversion are things code does perfectly and models do not, so the model is
never trusted with them.
"""
from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import fitz  # PyMuPDF

from . import config, llm
from .normalize import parse_amount, parse_date, rate_to_tax_code

_STR = {"type": ["string", "null"]}

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "is_invoice", "addressee", "bank_account_printed", "supplier_name", "supplier_registration_no", "invoice_number",
        "issue_date_printed", "due_date_printed", "header_total_printed",
        "subtotal_printed", "total_printed", "tax_lines", "lines",
        "handwritten_marks", "unreadable_fields",
    ],
    "properties": {
        "is_invoice": {"type": "boolean"},
        "addressee": _STR,
        "bank_account_printed": _STR,
        "supplier_name": _STR,
        "supplier_registration_no": _STR,
        "invoice_number": _STR,
        "issue_date_printed": _STR,
        "due_date_printed": _STR,
        "header_total_printed": _STR,
        "subtotal_printed": _STR,
        "total_printed": _STR,
        "tax_lines": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["rate_printed", "taxable_base_printed", "tax_printed"],
                "properties": {
                    "rate_printed": _STR,
                    "taxable_base_printed": _STR,
                    "tax_printed": _STR,
                },
            },
        },
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "description", "quantity_printed", "unit",
                    "unit_price_printed", "tax_rate_printed", "amount_printed",
                ],
                "properties": {
                    "description": _STR,
                    "quantity_printed": _STR,
                    "unit": _STR,
                    "unit_price_printed": _STR,
                    "tax_rate_printed": _STR,
                    "amount_printed": _STR,
                },
            },
        },
        "handwritten_marks": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["text", "near", "kind", "affected_field", "proposed_value"],
                "properties": {
                    "text": {"type": "string"},
                    "near": _STR,
                    "kind": {
                        "type": "string",
                        "enum": ["receipt_stamp", "field_correction", "urgent_or_memo", "other"],
                    },
                    "affected_field": {
                        "type": "string",
                        "enum": [
                            "none", "due_date", "issue_date", "amount",
                            "bank_account", "invoice_number", "supplier", "other",
                        ],
                    },
                    "proposed_value": _STR,
                },
            },
        },
        "unreadable_fields": {"type": "array", "items": {"type": "string"}},
    },
}

SYSTEM_PROMPT = """You transcribe Japanese supplier invoices (請求書) for an accounts-payable team.
You are a careful transcriber, not an accountant: copy what is PRINTED, do not calculate,
do not correct, do not guess.

Rules:
- Copy every number exactly as printed, as a string, including ¥, commas and the
  minus marks △ or ▲ (e.g. "△30,000"). Never compute a missing number.
- Copy dates exactly as printed, including Japanese era dates (e.g. "令和8年2月5日").
- supplier = the ISSUER of the invoice (usually top-right with 登録番号), NOT the
  addressee marked 御中 (株式会社サンプル商事 is the customer, never the supplier).
- addressee = the company the invoice is addressed to (the name before 御中), as printed.
- bank_account_printed = the printed お振込先 line (bank, branch, account type and number),
  exactly as printed, ignoring any handwriting on it.
- supplier_registration_no = the 登録番号 printed near the supplier (T + 13 digits).
- header_total_printed = the boxed 御請求金額 near the top. total_printed = the 合計 row.
- tax_lines = one entry per 消費税 row: rate (e.g. "10%"), the 対象 base, and the tax.
- lines = every item row on every page, in order. Use null for an empty cell
  (e.g. quantity and unit price are often empty when the unit is 式).
  tax_rate_printed = that row's 税率 column if the table has one, else null.
- Handwriting, stamps and pen marks are NOT printed content. Never merge them into the
  printed fields. List each one in handwritten_marks: its text, what it is near,
  kind (receipt_stamp, field_correction, urgent_or_memo, other), which field it
  would change if it is a correction (affected_field), and the value it proposes
  (e.g. "→3/15に変更" next to the due date => affected_field "due_date",
  proposed_value "3/15").
- If something is unreadable, put the field name in unreadable_fields and use null.
- If the document is not an invoice, set is_invoice=false."""


@dataclass
class LoadedDocument:
    path: Path
    sha256: str
    kind: str  # pdf_text | pdf_scan | image
    page_pngs: list  # list[bytes]
    text_layer: str


@dataclass
class Candidate:
    """Accounting-ready values derived in code from a transcription."""
    addressee: Optional[str] = None
    bank_account: Optional[str] = None
    supplier_name: Optional[str] = None
    supplier_registration_no: Optional[str] = None
    invoice_number: Optional[str] = None
    issue_date: Optional[str] = None
    due_date: Optional[str] = None
    header_total: Optional[int] = None
    subtotal: Optional[int] = None
    total: Optional[int] = None
    tax_lines: list = field(default_factory=list)  # [{tax_code, base, tax}]
    lines: list = field(default_factory=list)  # api-shaped lines
    handwritten_marks: list = field(default_factory=list)
    unreadable_fields: list = field(default_factory=list)
    parse_problems: list = field(default_factory=list)

    @property
    def tax_amount(self) -> Optional[int]:
        values = [t["tax"] for t in self.tax_lines]
        if not values or any(v is None for v in values):
            return None
        return sum(values)


def load_document(path: Path) -> LoadedDocument:
    data = path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    if path.suffix.lower() == ".pdf":
        doc = fitz.open(stream=data, filetype="pdf")
        pngs, texts = [], []
        for page in doc:
            texts.append(page.get_text())
            pngs.append(page.get_pixmap(dpi=200).tobytes("png"))
        text = "\n".join(texts).strip()
        kind = "pdf_text" if len(text) > 20 else "pdf_scan"
        return LoadedDocument(path, sha, kind, pngs, text)
    pix = fitz.Pixmap(str(path))
    if pix.alpha:
        pix = fitz.Pixmap(pix, 0)
    return LoadedDocument(path, sha, "image", [pix.tobytes("png")], "")


def transcribe(doc: LoadedDocument, model: str) -> llm.LLMResult:
    user_text = (
        f"Transcribe this invoice. It has {len(doc.page_pngs)} page image(s); "
        "lines may continue on the next page."
    )
    if doc.text_layer:
        user_text += (
            "\n\nThe PDF also has this embedded text layer (reliable characters, "
            "but reading order may be scrambled). Use it to confirm characters:\n"
            + doc.text_layer[:6000]
        )
    return llm.call_vision_json(
        file_sha=doc.sha256,
        model=model,
        system=SYSTEM_PROMPT,
        user_text=user_text,
        images_b64_png=[base64.b64encode(p).decode() for p in doc.page_pngs],
        schema=SCHEMA,
    )


def build_candidate(t: dict) -> Candidate:
    """Interpret a transcription with deterministic code."""
    c = Candidate()
    c.addressee = t.get("addressee")
    c.bank_account = t.get("bank_account_printed")
    c.supplier_name = t.get("supplier_name")
    c.supplier_registration_no = t.get("supplier_registration_no")
    c.invoice_number = (t.get("invoice_number") or "").strip() or None
    c.issue_date = parse_date(t.get("issue_date_printed"))
    c.due_date = parse_date(t.get("due_date_printed"))
    if t.get("issue_date_printed") and not c.issue_date:
        c.parse_problems.append(f"issue date not parseable: {t.get('issue_date_printed')!r}")
    if t.get("due_date_printed") and not c.due_date:
        c.parse_problems.append(f"due date not parseable: {t.get('due_date_printed')!r}")
    c.header_total = parse_amount(t.get("header_total_printed"))
    c.subtotal = parse_amount(t.get("subtotal_printed"))
    c.total = parse_amount(t.get("total_printed"))

    for row in t.get("tax_lines") or []:
        c.tax_lines.append(
            {
                "tax_code": rate_to_tax_code(row.get("rate_printed")),
                "rate_printed": row.get("rate_printed"),
                "base": parse_amount(row.get("taxable_base_printed")),
                "tax": parse_amount(row.get("tax_printed")),
            }
        )

    # When the line table has no 税率 column and there is exactly one tax row,
    # every line takes that rate. Otherwise the line must say its own rate.
    tax_codes = {tl["tax_code"] for tl in c.tax_lines if tl["tax_code"]}
    default_code = next(iter(tax_codes)) if len(tax_codes) == 1 else None

    for index, row in enumerate(t.get("lines") or []):
        code = rate_to_tax_code(row.get("tax_rate_printed")) or default_code
        if code is None:
            c.parse_problems.append(f"line {index + 1}: tax rate unknown")
        amount = parse_amount(row.get("amount_printed"))
        if amount is None:
            c.parse_problems.append(f"line {index + 1}: amount not parseable: {row.get('amount_printed')!r}")
        c.lines.append(
            {
                "description": (row.get("description") or "").strip(),
                "quantity": parse_amount(row.get("quantity_printed")),
                "unit": (row.get("unit") or "").strip() or "式",
                "unit_price": parse_amount(row.get("unit_price_printed")),
                "amount": amount,
                "tax_code": code,
            }
        )
    c.handwritten_marks = t.get("handwritten_marks") or []
    c.unreadable_fields = t.get("unreadable_fields") or []
    return c
