"""Orchestrates: load -> transcribe (2 models) -> interpret -> verify -> decide -> register."""
from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from . import api_client, config, store
from .extract import Candidate, build_candidate, load_document, transcribe
from .llm import LLMError
from .normalize import normalize_reg_no
from .partners import match_partner
from .validate import (
    INFO, REVIEW, TAX_RATES, Issue, build_payload, check_arithmetic, check_completeness,
    check_addressee, check_bank, check_dates, check_handwriting, check_partner, check_second_opinion, check_tax_rules,
    check_text_layer,
)

SUPPORTED = {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def _registered_keys() -> set:
    return {(r["partner_code"], r["invoice_number"]) for r in api_client.invoices()}


def check_duplicates(conn, doc_id: int, partner_code: Optional[str], c: Candidate, registered: set) -> tuple:
    """Returns (status_override, issues). Exact duplicate = same supplier + invoice no.
    Near duplicate = same supplier, same total, same issue date, different number -
    the 'typo nearly made us pay twice' case from the client's email."""
    issues = []
    if not partner_code or not c.invoice_number:
        return None, issues
    if (partner_code, c.invoice_number) in registered:
        return "DUPLICATE", [Issue("DUPLICATE_REGISTERED", INFO,
                                   f"{partner_code} / {c.invoice_number} is already registered in "
                                   "the accounting system; not posted again")]
    twin = store.find_same_invoice(conn, partner_code, c.invoice_number, doc_id)
    if twin:
        return "DUPLICATE", [Issue("DUPLICATE_IN_BATCH", INFO,
                                   f"same supplier + invoice number as {twin['filename']} "
                                   f"(status {twin['status']}); likely a re-scan, not posted")]
    for other in store.all_documents(conn):
        if other["id"] == doc_id or other["status"] in ("REJECTED", "DUPLICATE", "FAILED"):
            continue
        payload = other.get("payload") or {}
        if (other.get("partner_code") == partner_code and other.get("total") == c.total
                and payload.get("issue_date") == c.issue_date
                and other.get("invoice_number") != c.invoice_number):
            issues.append(Issue("POSSIBLE_DUPLICATE", REVIEW,
                                f"same supplier, total and issue date as {other['filename']} "
                                f"({other.get('invoice_number')}) but a different invoice number"))
    return None, issues


def duplicate_problems(conn, doc_id: int, payload: dict) -> list:
    """Duplicate checks on an edited payload, for the approve path. A reviewer may have
    picked a partner or retyped the invoice number, so the pipeline's earlier check is stale."""
    problems = []
    partner, number = payload.get("partner_code"), payload.get("invoice_number")
    if not partner or not number:
        return problems
    for r in api_client.invoices():
        if r["partner_code"] == partner and r["invoice_number"] == number:
            problems.append(f"{partner} / {number} is already registered as {r['accounting_id']}")
        elif (r["partner_code"] == partner and r["total_amount"] == payload.get("total_amount")
              and r["issue_date"] == payload.get("issue_date")):
            problems.append(f"possible duplicate of {r['accounting_id']} ({r['invoice_number']}): "
                            "same supplier, total and issue date")
    twin = store.find_same_invoice(conn, partner, number, doc_id)
    if twin:
        problems.append(f"same supplier + invoice number as {twin['filename']} ({twin['status']})")
    return problems


def partner_problems(doc: dict, payload: dict, master: list) -> list:
    """The partner a reviewer picks must carry the 登録番号 printed on the invoice."""
    printed = normalize_reg_no((doc.get("partner_match") or {}).get("printed_reg_no"))
    chosen = next((p for p in master if p["partner_code"] == payload.get("partner_code")), None)
    if chosen is None:
        return []  # preview_api_checks reports "not in master"
    if printed and chosen.get("registration_no") != printed:
        return [f"{chosen['partner_code']} {chosen['name']} has registration no "
                f"{chosen.get('registration_no')}, but the invoice prints {printed}: "
                "this would book the invoice to a different company"]
    if not printed:
        return ["no registration number was read from the invoice; confirm the supplier by eye"]
    return []


def reconcile(conn, log=print) -> int:
    """The accounting system is the source of truth. A REGISTERED row whose entry is no
    longer in the API (e.g. the in-memory mock was restarted) goes back to review."""
    live = {(r["partner_code"], r["invoice_number"]) for r in api_client.invoices()}
    moved = 0
    for d in store.all_documents(conn):
        if d["status"] == "REGISTERED" and (d["partner_code"], d["invoice_number"]) not in live:
            issues = [i for i in d.get("issues") or [] if i["code"] != "NOT_IN_ACCOUNTING"]
            issues.append(Issue("NOT_IN_ACCOUNTING", REVIEW,
                                f"was registered as {d['accounting_id']}, but the accounting system "
                                "no longer has it. Check before registering again").to_dict())
            store.update(conn, d["id"], {"status": "NEEDS_REVIEW", "issues": issues, "accounting_id": None})
            store.audit(conn, d["id"], "system", "reconcile_missing", {"was": d["accounting_id"]})
            moved += 1
    if moved:
        log(f"Reconcile: {moved} entr{'y' if moved == 1 else 'ies'} missing from the accounting system, back to review")
    return moved


def process_file(conn, path: Path, master: list, registered: set, log=print) -> dict:
    doc = load_document(path)
    existing = store.by_sha(conn, doc.sha256)
    if existing and existing["status"] in store.FINAL | {"NEEDS_REVIEW"}:
        log(f"  {path.name}: already processed ({existing['status']}), skipped")
        return existing
    doc_id = store.upsert(conn, {"filename": path.name, "sha256": doc.sha256, "kind": doc.kind,
                                 "status": "PROCESSING"})
    try:
        # The two readings are independent, so they run in parallel.
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(transcribe, doc, config.PRIMARY_MODEL)
            f2 = pool.submit(transcribe, doc, config.SECOND_MODEL) if config.SECOND_MODEL else None
            primary = f1.result()
            second = f2.result() if f2 else None
        c = build_candidate(primary.data)
        c2 = build_candidate(second.data) if second else None
    except (LLMError, AttributeError, TypeError, KeyError, ValueError) as exc:
        store.update(conn, doc_id, {"status": "FAILED",
                                    "issues": [Issue("LLM_FAILED", REVIEW, str(exc)).to_dict()]})
        store.audit(conn, doc_id, "system", "llm_failed", {"error": str(exc)})
        log(f"  {path.name}: FAILED ({exc})")
        return store.get(conn, doc_id)

    match = match_partner(master, c.supplier_name, c.supplier_registration_no)

    issues = []
    issues += check_completeness(c, primary.data)
    issues += check_arithmetic(c)
    issues += check_tax_rules(c)
    issues += check_dates(c)
    issues += check_addressee(c, config.CUSTOMER_NAME)
    previous = store.previous_for_partner(conn, match.partner_code, doc_id)
    issues += check_bank(c, previous[0] if previous else None, previous[1] if previous else None)
    issues += check_partner(match)
    issues += check_handwriting(c)
    issues += check_text_layer(c, doc.text_layer)
    issues += check_second_opinion(c, c2, config.SECOND_MODEL)

    status_override, dup_issues = check_duplicates(conn, doc_id, match.partner_code, c, registered)
    issues += dup_issues

    payload = build_payload(c, match.partner_code)
    cost = sum(r.cost_usd or 0 for r in (primary, second) if r)
    seconds = sum(r.seconds for r in (primary, second) if r)
    fields = {
        "partner_code": match.partner_code,
        "partner_match": {"method": match.method, "detail": match.detail,
                          "printed_name": c.supplier_name,
                          "printed_reg_no": c.supplier_registration_no},
        "invoice_number": c.invoice_number,
        "total": c.total,
        "bank_account": c.bank_account,
        "transcription": primary.data,
        "second_transcription": second.data if second else None,
        "payload": payload,
        "llm_cost_usd": round(cost, 6),
        "llm_seconds": seconds,
    }
    store.audit(conn, doc_id, "system", "extracted",
                {"primary": primary.model, "second": second.model if second else None,
                 "from_cache": primary.from_cache})

    blocking = [i for i in issues if i.severity == REVIEW]
    if status_override == "DUPLICATE":
        fields.update(status="DUPLICATE", issues=[i.to_dict() for i in issues])
        store.update(conn, doc_id, fields)
        store.audit(conn, doc_id, "system", "duplicate_skipped", [i.to_dict() for i in dup_issues])
        log(f"  {path.name}: DUPLICATE - {dup_issues[0].message}")
    elif blocking:
        fields.update(status="NEEDS_REVIEW", issues=[i.to_dict() for i in issues])
        store.update(conn, doc_id, fields)
        store.audit(conn, doc_id, "system", "sent_to_review", [i.code for i in blocking])
        log(f"  {path.name}: NEEDS_REVIEW - " + "; ".join(sorted({i.code for i in blocking})))
    else:
        fields["issues"] = [i.to_dict() for i in issues]
        store.update(conn, doc_id, fields)
        result = register(conn, doc_id, payload, actor="system")
        log(f"  {path.name}: {result['status']}"
            + (f" as {result.get('accounting_id')}" if result.get("accounting_id") else ""))
    return store.get(conn, doc_id)


def register(conn, doc_id: int, payload: dict, actor: str) -> dict:
    """POST to the accounting API. Any refusal goes back to the review queue, never retried
    with altered numbers."""
    status_code, body = api_client.register(payload)
    store.audit(conn, doc_id, actor, "post_invoice",
                {"http": status_code, "response": body, "payload": payload})
    doc = store.get(conn, doc_id)
    issues = [i for i in (doc.get("issues") or []) if i["code"] != "API_REJECTED"]
    if status_code == 201 and body.get("success"):
        store.update(conn, doc_id, {"status": "REGISTERED", "api_response": body,
                                    "accounting_id": body["data"]["accounting_id"],
                                    "payload": payload, "issues": issues})
    elif body.get("error", {}).get("code") == "DUPLICATE_INVOICE" and actor == "system":
        issues.append(Issue("DUPLICATE_REGISTERED", INFO, body["error"]["message"]).to_dict())
        store.update(conn, doc_id, {"status": "DUPLICATE", "api_response": body, "issues": issues})
    else:
        err = body.get("error") or {}
        issues.append(Issue("API_REJECTED", REVIEW,
                            f"accounting API refused: {err.get('code')} - {err.get('message')} "
                            f"{err.get('details') or ''}").to_dict())
        store.update(conn, doc_id, {"status": "NEEDS_REVIEW", "api_response": body,
                                    "payload": payload, "issues": issues})
    return store.get(conn, doc_id)


def preview_api_checks(payload: dict, master_codes: set) -> list:
    """Re-run the accounting API's own rules locally, for the review screen, so a
    reviewer sees what the API will say before pressing Register."""
    problems = []
    if payload.get("partner_code") not in master_codes:
        problems.append("supplier is not in the partner master")
    lines = payload.get("lines") or []
    try:
        subtotal = sum(int(l["amount"]) for l in lines)
        by_code = {}
        for l in lines:
            by_code[l["tax_code"]] = by_code.get(l["tax_code"], 0) + int(l["amount"])
        tax = sum(math.floor(v * TAX_RATES[k]) for k, v in by_code.items())
    except (KeyError, TypeError, ValueError):
        return problems + ["a line has a missing amount or an unknown tax code"]
    if payload.get("subtotal") != subtotal:
        problems.append(f"subtotal should be {subtotal:,} (sum of lines)")
    if payload.get("tax_amount") != tax:
        problems.append(f"tax should be {tax:,} (per tax code, rounded down)")
    if payload.get("total_amount") != subtotal + tax:
        problems.append(f"total should be {subtotal + tax:,}")
    if payload.get("issue_date") and payload.get("due_date") and payload["due_date"] < payload["issue_date"]:
        problems.append("due date is before issue date")
    return problems


def run_batch(conn, folder: Path, log=print) -> list:
    master = api_client.partners()
    reconcile(conn, log=log)
    registered = _registered_keys()
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in SUPPORTED)
    log(f"Processing {len(files)} file(s) from {folder}  "
        f"[primary={config.PRIMARY_MODEL}, second={config.SECOND_MODEL or 'off'}, mode={config.LLM_MODE}]")
    results = []
    for path in files:
        results.append(process_file(conn, path, master, registered, log=log))
        registered = _registered_keys()
    return results
