"""End-to-end against the real mock API, using recorded model responses (no key needed).

Starts accounting_api.py on :8080 if it is not running, wipes it, runs the batch,
and checks every invoice lands where an accountant would put it.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["LLM_MODE"] = "replay"

from intake import api_client, config, store  # noqa: E402
from intake.pipeline import run_batch  # noqa: E402


class EndToEnd(unittest.TestCase):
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
        config.DB_PATH = cls.tmp / "test.sqlite3"
        cls.conn = store.connect()
        run_batch(cls.conn, config.INVOICE_DIR, log=lambda *_: None)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        api_client.reset()
        shutil.rmtree(cls.tmp, ignore_errors=True)
        if cls.proc:
            cls.proc.terminate()
            cls.proc.wait()

    def test_routing_matches_ground_truth(self):
        truth = json.loads((ROOT / "eval" / "ground_truth.json").read_text(encoding="utf-8"))
        docs = {d["filename"]: d for d in store.all_documents(self.conn)}
        for filename, t in truth.items():
            with self.subTest(filename):
                self.assertEqual(docs[filename]["status"], t["expected_status"])

    def test_registered_entries_equal_ground_truth(self):
        truth = json.loads((ROOT / "eval" / "ground_truth.json").read_text(encoding="utf-8"))
        registered = {(r["partner_code"], r["invoice_number"]): r for r in api_client.invoices()}
        self.assertEqual(len(registered), 8)
        for t in truth.values():
            if t["expected_status"] != "REGISTERED":
                continue
            r = registered[(t["partner_code"], t["invoice_number"])]
            for key in ("issue_date", "due_date", "subtotal", "tax_amount", "total_amount"):
                self.assertEqual(r[key], t[key], f"{t['invoice_number']} {key}")
            self.assertEqual(r["line_count"], len(t["lines"]))
        # the API does not return lines, so compare what was posted (stored payload)
        docs = {d["filename"]: d for d in store.all_documents(self.conn)}
        for filename, t in truth.items():
            if t["expected_status"] != "REGISTERED":
                continue
            posted = docs[filename]["payload"]["lines"]
            key = lambda l: (l["amount"], l["quantity"], l["unit_price"], l["tax_code"])
            self.assertEqual(sorted(map(key, posted)), sorted(map(key, t["lines"])), filename)

    def test_rerun_is_idempotent(self):
        before = len(api_client.invoices())
        run_batch(self.conn, config.INVOICE_DIR, log=lambda *_: None)
        self.assertEqual(len(api_client.invoices()), before)


if __name__ == "__main__":
    unittest.main()
