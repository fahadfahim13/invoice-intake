"""Review screen: a local web page where accounting staff see the invoice image next to
the extracted entry, fix fields, see what the accounting API will say, and register or
reject. Standard library only. Binds to 127.0.0.1."""
from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import api_client, config, store
from .extract import load_document
from .pipeline import duplicate_problems, partner_problems, preview_api_checks, register

UI_FILE = Path(__file__).with_name("review_ui.html")
_lock = threading.Lock()
_page_cache: dict = {}

DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class BadRequest(ValueError):
    pass


def _pages(doc: dict) -> list:
    key = doc["sha256"]
    if key not in _page_cache:
        path = config.INVOICE_DIR / doc["filename"]
        if not path.exists():
            return []
        _page_cache[key] = load_document(path).page_pngs
    return _page_cache[key]


def _int_or_none(value, name: str, required: bool):
    if value is None and not required:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise BadRequest(f"{name} must be a whole number of yen")
    return value


def clean_payload(raw) -> dict:
    """Type-check a payload coming from the browser. The accounting API checks again;
    this just makes sure nothing odd is stored or echoed back into the page."""
    if not isinstance(raw, dict):
        raise BadRequest("payload must be an object")
    out = {"currency": "JPY"}
    partner = raw.get("partner_code")
    if partner is not None and not isinstance(partner, str):
        raise BadRequest("partner_code must be text")
    out["partner_code"] = partner or None
    for key in ("invoice_number", "issue_date", "due_date"):
        value = raw.get(key)
        if not isinstance(value, str) or not value.strip():
            raise BadRequest(f"{key} is required")
        out[key] = value.strip()
    for key in ("issue_date", "due_date"):
        if not DATE.match(out[key]):
            raise BadRequest(f"{key} must be YYYY-MM-DD")
    lines = raw.get("lines")
    if not isinstance(lines, list) or not lines:
        raise BadRequest("at least one line is required")
    out["lines"] = []
    for i, line in enumerate(lines, 1):
        if not isinstance(line, dict):
            raise BadRequest(f"line {i} is malformed")
        desc, unit, code = line.get("description"), line.get("unit"), line.get("tax_code")
        if not isinstance(desc, str) or not desc.strip():
            raise BadRequest(f"line {i}: description is required")
        if not isinstance(unit, str) or not unit.strip():
            raise BadRequest(f"line {i}: unit is required")
        if code not in ("T10", "T08"):
            raise BadRequest(f"line {i}: tax code must be T10 or T08")
        out["lines"].append({
            "description": desc.strip(), "unit": unit.strip(), "tax_code": code,
            "quantity": _int_or_none(line.get("quantity"), f"line {i} quantity", False),
            "unit_price": _int_or_none(line.get("unit_price"), f"line {i} unit price", False),
            "amount": _int_or_none(line.get("amount"), f"line {i} amount", True),
        })
    for key in ("subtotal", "tax_amount", "total_amount"):
        out[key] = _int_or_none(raw.get(key), key, True)
    return out


def make_handler(conn):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the console readable
            pass

        def _send(self, status: int, data: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _json(self, status: int, body) -> None:
            self._send(status, json.dumps(body, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _same_origin_json(self) -> bool:
            """Blocks cross-site requests: a page on another site cannot send a custom
            header or application/json without a CORS preflight, which we never answer."""
            if self.headers.get("X-Intake") != "1":
                return False
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return False
            origin = self.headers.get("Origin")
            allowed = {f"http://127.0.0.1:{config.REVIEW_PORT}", f"http://localhost:{config.REVIEW_PORT}"}
            return origin is None or origin in allowed

        def do_GET(self):
            try:
                self._get()
            except api_client.ApiUnavailable as exc:
                self._json(503, {"error": str(exc)})

        def _get(self):
            if self.path in ("/", "/index.html"):
                self._send(200, UI_FILE.read_bytes(), "text/html; charset=utf-8")
                return
            if self.path == "/api/documents":
                with _lock:
                    docs = store.all_documents(conn)
                slim = [{k: d.get(k) for k in ("id", "filename", "status", "partner_code", "invoice_number",
                                               "total", "accounting_id", "issues")} for d in docs]
                self._json(200, slim)
                return
            if self.path == "/api/partners":
                self._json(200, api_client.partners())
                return
            m = re.fullmatch(r"/api/documents/(\d+)", self.path)
            if m:
                with _lock:
                    doc = store.get(conn, int(m.group(1)))
                    if not doc:
                        self._json(404, {"error": "not found"})
                        return
                    doc["audit"] = store.audit_for(conn, doc["id"])
                doc["page_count"] = len(_pages(doc))
                codes = {p["partner_code"] for p in api_client.partners()}
                doc["api_preview"] = preview_api_checks(doc.get("payload") or {}, codes)
                self._json(200, doc)
                return
            m = re.fullmatch(r"/pages/(\d+)/(\d+)\.png", self.path)
            if m:
                with _lock:
                    doc = store.get(conn, int(m.group(1)))
                pages = _pages(doc) if doc else []
                index = int(m.group(2))
                if index >= len(pages):
                    self._json(404, {"error": "no such page (file moved or deleted?)"})
                    return
                self._send(200, pages[index], "image/png")
                return
            self._json(404, {"error": "not found"})

        def do_POST(self):
            m = re.fullmatch(r"/api/documents/(\d+)/(check|approve|reject)", self.path)
            if not m:
                self._json(404, {"error": "not found"})
                return
            if not self._same_origin_json():
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self._json(403, {"error": "requests must come from the review screen"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise BadRequest("body must be a JSON object")
                reviewer = body.get("reviewer")
                if reviewer is not None and not isinstance(reviewer, str):
                    raise BadRequest("reviewer must be text")
                self._post(int(m.group(1)), m.group(2), body, (reviewer or "").strip())
            except (BadRequest, json.JSONDecodeError) as exc:
                self._json(400, {"error": str(exc)})
            except api_client.ApiUnavailable as exc:
                self._json(503, {"error": str(exc)})

        def _post(self, doc_id: int, action: str, body: dict, reviewer: str):
            with _lock:
                doc = store.get(conn, doc_id)
                if not doc:
                    self._json(404, {"error": "not found"})
                    return
                if action == "check":
                    payload = clean_payload(body.get("payload"))
                    codes = {p["partner_code"] for p in api_client.partners()}
                    master = api_client.partners()
                    self._json(200, {"problems": preview_api_checks(payload, codes),
                                     "warnings": duplicate_problems(conn, doc_id, payload)
                                     + partner_problems(doc, payload, master)})
                    return
                # Only items waiting for a person can be decided. A stale tab cannot
                # register something another reviewer already rejected.
                if doc["status"] != "NEEDS_REVIEW":
                    self._json(409, {"error": f"document is {doc['status']}, not waiting for review"})
                    return
                if not reviewer:
                    raise BadRequest("reviewer name is required (it goes into the audit trail)")
                if action == "reject":
                    reason = body.get("reason")
                    if not isinstance(reason, str) or not reason.strip():
                        raise BadRequest("a reason is required to reject")
                    store.update(conn, doc_id, {"status": "REJECTED"})
                    store.audit(conn, doc_id, reviewer, "rejected", {"reason": reason.strip()})
                    self._json(200, store.get(conn, doc_id))
                    return
                payload = clean_payload(body.get("payload"))
                warnings = (duplicate_problems(conn, doc_id, payload)
                            + partner_problems(doc, payload, api_client.partners()))
                note = body.get("note") if isinstance(body.get("note"), str) else None
                if warnings and (body.get("confirm_warnings") is not True or not (note or "").strip()):
                    self._json(409, {"error": "needs confirmation", "warnings": warnings})
                    return
                before = doc.get("payload") or {}
                changes = {k: {"from": before.get(k), "to": payload.get(k)}
                           for k in set(before) | set(payload) if before.get(k) != payload.get(k)}
                store.audit(conn, doc_id, reviewer, "approved",
                            {"changes": changes, "note": note, "overridden_warnings": warnings,
                             "acknowledged_issues": [i["code"] for i in doc.get("issues") or []]})
                store.update(conn, doc_id, {"partner_code": payload.get("partner_code"),
                                            "invoice_number": payload.get("invoice_number"),
                                            "total": payload.get("total_amount")})
                self._json(200, register(conn, doc_id, payload, actor=reviewer))

    return Handler


def serve(conn, port: int = None) -> ThreadingHTTPServer:
    port = port or config.REVIEW_PORT
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(conn))
