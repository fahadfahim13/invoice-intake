"""Single entry point.

    python run.py              # start the mock accounting API if needed, process
                               # samples/invoices, print a report, open the review screen
    python run.py --reset      # wipe local state and DELETE /invoices first
    python run.py --no-ui      # batch only (for cron / CI)
    python run.py --mode live  # force fresh LLM calls (needs OPENROUTER_API_KEY)
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    parser = argparse.ArgumentParser(description="Invoice intake: read, verify, register.")
    parser.add_argument("--folder", help="folder with invoice files (default samples/invoices)")
    parser.add_argument("--mode", choices=["auto", "live", "replay"], help="LLM mode (default auto)")
    parser.add_argument("--reset", action="store_true", help="start over: clear local state and the LOCAL MOCK accounting API (refused for any other URL)")
    parser.add_argument("--no-ui", action="store_true", help="do not start the review screen")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser tab")
    args = parser.parse_args()

    if args.mode:
        os.environ["LLM_MODE"] = args.mode
    if args.folder:
        os.environ["INVOICE_DIR"] = str(Path(args.folder).resolve())
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except AttributeError:
            pass

    # Imported after env overrides so config picks them up.
    from intake import api_client, config, store
    from intake.pipeline import run_batch
    from intake.review_server import serve

    api_proc = None
    if not api_client.health():
        print("Starting mock accounting API on", config.ACCOUNTING_API_URL)
        api_proc = subprocess.Popen([sys.executable, str(ROOT / "accounting_api.py")],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            if api_client.health():
                break
            time.sleep(0.1)
        else:
            print("Accounting API did not start", file=sys.stderr)
            return 1

    if args.reset:
        if not any(h in config.ACCOUNTING_API_URL for h in ("localhost", "127.0.0.1")):
            print("--reset deletes every invoice in the accounting system; it only runs "
                  "against the local mock.", file=sys.stderr)
            return 1
        api_client.reset()
        if config.STATE_DIR.exists():
            try:
                shutil.rmtree(config.STATE_DIR)
            except OSError as exc:
                print(f"Could not remove {config.STATE_DIR} ({exc}). Is another run.py "
                      "(review screen) still open? Stop it and retry.", file=sys.stderr)
                return 1
        print("Reset: accounting API emptied, local state removed")

    conn = store.connect()
    results = run_batch(conn, config.INVOICE_DIR)

    print("\nSummary")
    print(f"{'file':<18}{'status':<14}{'partner':<9}{'invoice no':<16}{'total':>12}  acct id / reasons")
    for d in sorted(store.all_documents(conn), key=lambda d: d["filename"]):
        reasons = sorted({i["code"] for i in d.get("issues") or [] if i["severity"] == "REVIEW"})
        tail = d.get("accounting_id") or ", ".join(reasons) or ", ".join(
            sorted({i["code"] for i in d.get("issues") or []}))
        total = f"{d['total']:,}" if d.get("total") is not None else "-"
        print(f"{d['filename']:<18}{d['status']:<14}{d.get('partner_code') or '-':<9}"
              f"{d.get('invoice_number') or '-':<16}{total:>12}  {tail}")
    cost = sum(d.get("llm_cost_usd") or 0 for d in results)
    print(f"\nLLM cost recorded for these documents: ${cost:.4f}")

    if args.no_ui:
        if api_proc:
            api_proc.terminate()
        return 0

    server = serve(conn)
    url = f"http://127.0.0.1:{config.REVIEW_PORT}/"
    print(f"\nReview screen: {url}   (Ctrl+C to stop)")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if api_proc:
            api_proc.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())
