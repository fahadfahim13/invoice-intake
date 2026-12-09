"""Field-level accuracy of each model against the labelled set, plus whether the
pipeline routed each invoice the way a careful accountant would.

    python eval/evaluate.py            # uses recorded LLM responses (no key needed)

Ground truth (eval/ground_truth.json): the expected entry and routing for each invoice,
checked field by field against the images.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from intake import config, store  # noqa: E402
from intake.extract import build_candidate, load_document  # noqa: E402
from intake.llm import _cache_path  # noqa: E402
from intake.partners import match_partner  # noqa: E402
import accounting_api  # noqa: E402  (only for its partner master; does not start a server)
import unicodedata  # noqa: E402

FIELDS = ["invoice_number", "issue_date", "due_date", "subtotal", "tax_amount", "total_amount"]


def _text(value) -> str:
    return "".join(unicodedata.normalize("NFKC", value or "").split())


def compare(candidate, truth) -> dict:
    got = {
        "invoice_number": candidate.invoice_number,
        "issue_date": candidate.issue_date,
        "due_date": candidate.due_date,
        "subtotal": candidate.subtotal,
        "tax_amount": candidate.tax_amount,
        "total_amount": candidate.total,
    }
    result = {f: got[f] == truth[f] for f in FIELDS}
    match = match_partner(accounting_api.PARTNERS, candidate.supplier_name, candidate.supplier_registration_no)
    result["supplier"] = match.partner_code == truth["partner_code"]
    t_lines, c_lines = truth["lines"], candidate.lines
    result["line_count"] = len(t_lines) == len(c_lines)
    keys = ("quantity", "unit_price", "amount", "tax_code")
    pairs = list(zip(sorted(t_lines, key=lambda l: l["amount"]),
                     sorted(c_lines, key=lambda l: l["amount"] or 0)))
    result["line numbers"] = len(t_lines) == len(c_lines) and all(
        all(a[k] == b[k] for k in keys) for a, b in pairs)
    result["line descriptions"] = len(t_lines) == len(c_lines) and all(
        _text(a["description"]) == _text(b["description"]) and _text(a["unit"]) == _text(b["unit"])
        for a, b in pairs)
    return result


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    truth = json.loads((ROOT / "eval" / "ground_truth.json").read_text(encoding="utf-8"))
    models = [m for m in (config.PRIMARY_MODEL, config.SECOND_MODEL) if m]
    failed = False
    for model in models:
        totals, misses = {}, []
        for filename, t in truth.items():
            doc = load_document(config.INVOICE_DIR / filename)
            path = _cache_path(doc.sha256, model)
            if not path.exists():
                misses.append(f"{filename}: no recording")
                continue
            cand = build_candidate(json.loads(path.read_text(encoding="utf-8"))["data"])
            for field, ok in compare(cand, t).items():
                totals.setdefault(field, [0, 0])
                totals[field][0] += ok
                totals[field][1] += 1
                if not ok:
                    misses.append(f"{filename}: {field}")
        print(f"\n== {model}")
        for field, (ok, n) in totals.items():
            print(f"  {field:<15} {ok:>2}/{n}")
        if misses:
            failed = True
            print("  misses: " + "; ".join(misses))

    db = config.DB_PATH
    if db.exists():
        conn = store.connect()
        print("\n== routing (pipeline decision vs what an accountant would do)")
        right = 0
        docs = {d["filename"]: d for d in store.all_documents(conn)}
        for filename, t in truth.items():
            got = docs.get(filename, {}).get("status")
            ok = got == t["expected_status"]
            right += ok
            mark = "ok " if ok else "XX "
            print(f"  {mark}{filename:<16} expected {t['expected_status']:<13} got {got}   {t['notes']}")
        print(f"  {right}/{len(truth)} routed as expected")
        # The unforgivable error is registering something wrong without a human.
        bad = [f for f, d in docs.items() if d["status"] == "REGISTERED"
               and d.get("payload") and f in truth
               and any(d["payload"].get(k) != truth[f][k] for k in ("partner_code", "invoice_number",
                                                                       "issue_date", "due_date", "total_amount"))]
        print(f"  registered with a wrong header field: {len(bad)} {bad if bad else ''}")
        failed = failed or right != len(truth) or bool(bad)
    else:
        print("\n(no state/intake.sqlite3 yet: run `python run.py --no-ui` first to score routing)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
