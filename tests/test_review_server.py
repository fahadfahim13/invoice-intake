"""Review screen API: the human path must be as safe as the automatic one.

Every case here came from the review rounds: a cross-site page approving an invoice,
booking to the wrong supplier, re-registering a near-duplicate, locking a real invoice
as DUPLICATE, approving something already rejected, and malformed bodies.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["LLM_MODE"] = "replay"

from intake import api_client, config, store  # noqa: E402
from intake.pipeline import run_batch  # noqa: E402
from intake.review_server import serve  # noqa: E402

PORT = 8799


def call(path, body=None, headers=None, raw=None):
    hdrs = {"Content-Type": "application/json", "X-Intake": "1"}
    if headers is not None:
        hdrs = headers
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=data, headers=hdrs,
                                 method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


class ReviewServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proc = None
        if not api_client.health():
            cls.proc = subprocess.Popen([sys.executable, str(ROOT / "accounting_api.py")],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(50):
                if api_client.health():
                    break
                time.sleep(0.1)
        api_client.reset()
        cls.tmp = Path(tempfile.mkdtemp())
        config.STATE_DIR = cls.tmp
        config.DB_PATH = cls.tmp / "review.sqlite3"
        config.REVIEW_PORT = PORT
        cls.conn = store.connect()
        run_batch(cls.conn, config.INVOICE_DIR, log=lambda *_: None)
        cls.ids = {d["filename"]: d["id"] for d in store.all_documents(cls.conn)}
        cls.server = serve(cls.conn, PORT)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.conn.close()
        api_client.reset()
        shutil.rmtree(cls.tmp, ignore_errors=True)
        if cls.proc:
            cls.proc.terminate()
            cls.proc.wait()

    def doc(self, name):
        return call(f"/api/documents/{self.ids[name]}")[1]

    def test_cross_site_post_is_refused(self):
        doc_id = self.ids["invoice_09.pdf"]
        status, _ = call(f"/api/documents/{doc_id}/approve", raw=b'{"reviewer":"x"}',
                         headers={"Content-Type": "text/plain"})
        self.assertEqual(status, 403)
        status, _ = call(f"/api/documents/{doc_id}/approve", {"reviewer": "x"},
                         headers={"Content-Type": "application/json", "X-Intake": "1",
                                  "Origin": "https://evil.example"})
        self.assertEqual(status, 403)

    def test_malformed_bodies_get_400_and_change_nothing(self):
        doc_id = self.ids["invoice_09.pdf"]
        before = self.doc("invoice_09.pdf")["payload"]
        for body in ({"reviewer": "t", "payload": {}}, {"reviewer": "t", "payload": None},
                     {"reviewer": 5}):
            self.assertEqual(call(f"/api/documents/{doc_id}/approve", body)[0], 400, body)
        self.assertEqual(call(f"/api/documents/{doc_id}/approve", raw=b"not json")[0], 400)
        bad = dict(before, total_amount="147,497<script>")
        self.assertEqual(call(f"/api/documents/{doc_id}/approve", {"reviewer": "t", "payload": bad})[0], 400)
        self.assertEqual(self.doc("invoice_09.pdf")["payload"], before)

    def test_wrong_supplier_needs_explicit_override(self):
        d = self.doc("invoice_10.jpg")
        payload = dict(d["payload"], partner_code="P-1002")  # 佐藤商店, not 新星ロジスティクス
        status, body = call(f"/api/documents/{d['id']}/approve", {"reviewer": "t", "payload": payload})
        self.assertEqual(status, 409)
        self.assertTrue(any("different company" in w for w in body["warnings"]))
        self.assertEqual(self.doc("invoice_10.jpg")["status"], "NEEDS_REVIEW")

    def test_near_duplicate_on_approve_is_caught(self):
        # The CEO's incident: invoice_01's content re-entered with a typo'd number.
        d10 = self.doc("invoice_10.jpg")
        d01 = self.doc("invoice_01.pdf")
        payload = dict(d01["payload"], invoice_number="YM-2026-01O7")
        status, body = call(f"/api/documents/{d10['id']}/approve", {"reviewer": "t", "payload": payload})
        self.assertEqual(status, 409)
        self.assertTrue(any("possible duplicate" in w for w in body["warnings"]))

    def test_reviewer_edit_hitting_api_duplicate_is_not_locked(self):
        d09 = self.doc("invoice_09.pdf")
        d01 = self.doc("invoice_01.pdf")
        payload = dict(d01["payload"])  # exactly invoice_01: the API answers DUPLICATE_INVOICE
        status, body = call(f"/api/documents/{d09['id']}/approve",
                            {"reviewer": "t", "payload": payload, "note": "test",
                             "confirm_warnings": True})
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "NEEDS_REVIEW")  # still in the queue, not DUPLICATE

    def test_only_waiting_items_can_be_decided(self):
        d04 = self.doc("invoice_04.jpg")  # auto-registered
        self.assertEqual(call(f"/api/documents/{d04['id']}/reject", {"reviewer": "t", "reason": "x"})[0], 409)

    def test_reject_then_approve_is_refused(self):
        d = self.doc("invoice_08.jpg")
        self.assertEqual(call(f"/api/documents/{d['id']}/reject", {"reviewer": "t", "reason": ""})[0], 400)
        self.assertEqual(call(f"/api/documents/{d['id']}/reject", {"reviewer": "t", "reason": "fake"})[0], 200)
        status, _ = call(f"/api/documents/{d['id']}/approve", {"reviewer": "t", "payload": d["payload"]})
        self.assertEqual(status, 409)


if __name__ == "__main__":
    unittest.main()
