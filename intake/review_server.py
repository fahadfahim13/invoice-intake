"""Review screen: a local web page where accounting staff see the invoice image next to
the extracted entry, fix fields, see what the accounting API will say, and register or
reject. Standard library only."""
from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import api_client, config, store
from .extract import load_document
from .pipeline import preview_api_checks, register

UI_FILE = Path(__file__).with_name("review_ui.html")
_lock = threading.Lock()
_page_cache: dict = {}


def _pages(doc: dict) -> list:
    key = doc["sha256"]
    if key not in _page_cache:
        path = config.INVOICE_DIR / doc["filename"]
        _page_cache[key] = load_document(path).page_pngs
    return _page_cache[key]


def make_handler(conn):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the console readable
            pass

        def _json(self, status: int, body) -> None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(length) or b"{}")

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                data = UI_FILE.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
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
                doc = store.get(conn, int(m.group(1)))
                pages = _pages(doc) if doc else []
                index = int(m.group(2))
                if index >= len(pages):
                    self._json(404, {"error": "no such page"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(pages[index])))
                self.end_headers()
                self.wfile.write(pages[index])
                return
            self._json(404, {"error": "not found"})

        def do_POST(self):
            m = re.fullmatch(r"/api/documents/(\d+)/(check|approve|reject)", self.path)
            if not m:
                self._json(404, {"error": "not found"})
                return
            doc_id, action = int(m.group(1)), m.group(2)
            body = self._body()
            reviewer = (body.get("reviewer") or "").strip() or "reviewer"
            with _lock:
                doc = store.get(conn, doc_id)
                if not doc:
                    self._json(404, {"error": "not found"})
                    return
                if action == "check":
                    codes = {p["partner_code"] for p in api_client.partners()}
                    self._json(200, {"problems": preview_api_checks(body.get("payload") or {}, codes)})
                    return
                if doc["status"] in ("REGISTERED", "DUPLICATE"):
                    self._json(409, {"error": f"document is already {doc['status']}"})
                    return
                if action == "reject":
                    store.update(conn, doc_id, {"status": "REJECTED"})
                    store.audit(conn, doc_id, reviewer, "rejected", {"reason": body.get("reason")})
                    self._json(200, store.get(conn, doc_id))
                    return
                payload = body.get("payload") or {}
                before = doc.get("payload") or {}
                changes = {k: {"from": before.get(k), "to": payload.get(k)}
                           for k in set(before) | set(payload) if before.get(k) != payload.get(k)}
                store.audit(conn, doc_id, reviewer, "approved",
                            {"changes": changes, "note": body.get("note"),
                             "acknowledged_issues": [i["code"] for i in doc.get("issues") or []]})
                result = register(conn, doc_id, payload, actor=reviewer)
                if result["status"] == "REGISTERED":
                    store.update(conn, doc_id, {"partner_code": payload.get("partner_code"),
                                                "invoice_number": payload.get("invoice_number"),
                                                "total": payload.get("total_amount")})
                self._json(200, store.get(conn, doc_id))

    return Handler


def serve(conn, port: int = None) -> ThreadingHTTPServer:
    port = port or config.REVIEW_PORT
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(conn))
