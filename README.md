# Invoice intake — read, verify, register

[![tests](https://github.com/fahadfahim13/invoice-intake/actions/workflows/ci.yml/badge.svg)](https://github.com/fahadfahim13/invoice-intake/actions/workflows/ci.yml)

Reads supplier invoices (PDF, scans, photos; Japanese), turns them into accounting
entries, checks them, registers the safe ones in the accounting system through its API,
and puts everything else in a review queue with the reason it is there.

The full write-up is in [SUBMISSION.md](SUBMISSION.md).

## Run it (one command)

Python 3.9+ and one package.

```bash
pip install -r requirements.txt      # PyMuPDF (PDF rendering + text layer)
python run.py --reset
```

That one command:

1. starts the mock accounting API (`accounting_api.py`, unchanged) on :8080 if it is not running,
2. processes the 12 invoices in `samples/invoices/`,
3. prints a summary table,
4. opens the review screen at http://127.0.0.1:8765/ (Ctrl+C stops everything).

**No API key is needed to try it.** Every model response used for the sample invoices is
recorded in `fixtures/llm_cache/`, and the default mode replays a recording when one exists.
To read new invoices, or to force fresh calls, put a key in `.env`:

```
OPENROUTER_API_KEY=sk-or-...
```

and run `python run.py --mode live` (or drop new files into a folder and use `--folder`).

| Option | What it does |
|---|---|
| `--reset` | empty the accounting API and the local queue first |
| `--no-ui` | batch only, no review screen (for a scheduled job) |
| `--mode replay\|live\|auto` | recorded responses only / always call the model / replay if recorded (default) |
| `--folder PATH` | read invoices from another folder |

Environment: `PRIMARY_MODEL` (default `google/gemini-3.1-flash-lite`), `SECOND_MODEL`
(default `qwen/qwen3-vl-235b-a22b-instruct`; empty disables the cross-check),
`ACCOUNTING_API_URL`, `ACCOUNTING_API_KEY`, `REVIEW_PORT`.

## Expected result on the samples

```
invoice_01.pdf    REGISTERED    P-1001   YM-2026-0107         334,400  ACC-0001
invoice_02.pdf    REGISTERED    P-1004   OSK-26-0112        1,560,988  ACC-0002
invoice_03.pdf    REGISTERED    P-1003   TF-2026-0115         125,357  ACC-0003
invoice_04.jpg    REGISTERED    P-1002   SATO-260118          240,900  ACC-0004
invoice_05.jpg    REGISTERED    P-1005   MIT-2026-011         436,700  ACC-0005
invoice_06.jpg    REGISTERED    P-1001   YM-2026-0122         102,300  ACC-0006
invoice_07.jpg    DUPLICATE     P-1001   YM-2026-0107         334,400  DUPLICATE_REGISTERED
invoice_08.jpg    NEEDS_REVIEW  P-1003   TF-2026-0125         118,936  HANDWRITTEN_CORRECTION
invoice_09.pdf    NEEDS_REVIEW  P-1004   OSK-26-0128          147,497  TOTAL_MISMATCH
invoice_10.jpg    NEEDS_REVIEW  -        SSL-2026-0203        214,280  PARTNER_NOT_IN_MASTER
invoice_11.jpg    REGISTERED    P-1002   SATO-260205          125,070  ACC-0007
invoice_12.jpg    REGISTERED    P-1005   MIT-2026-014         594,000  ACC-0008
```

## Screenshots

`docs/screenshots/`: the queue, and one view each for a duplicate (07), a handwritten
correction (08), a printed total that does not add up (09), an unknown supplier (10) and a
registered invoice with a discount line (12). Deep link to any item: `http://127.0.0.1:8765/#doc=8`.

## Tests and evaluation

```bash
python -m unittest discover -s tests -v   # rules + end-to-end against the real mock API
python eval/evaluate.py                    # field accuracy per model vs the labelled set
```

`eval/ground_truth.json` holds the expected entry and routing for each sample invoice,
checked field by field against the images, independently of the models' output. The end-to-end test asserts that every invoice is routed as an accountant
would route it and that every registered entry equals the hand label.

## Layout

```
run.py                   single entry point
accounting_api.py        the client's mock API, copied verbatim (not modified)
intake/extract.py        file -> page images + text layer -> model transcription -> candidate
intake/normalize.py      dates (incl. 令和), amounts (incl. △), tax rate -> code; pure code
intake/validate.py       every check that decides "automatic" vs "a person looks"
intake/partners.py       supplier matching: 登録番号 AND name/alias must agree
intake/pipeline.py       orchestration, duplicate detection, registration
intake/store.py          SQLite work queue + audit trail (state/intake.sqlite3)
intake/review_server.py  review screen (stdlib http.server) + review_ui.html
intake/llm.py            OpenRouter client with record/replay cache
eval/                    ground truth + evaluation
fixtures/llm_cache/      recorded model responses (also the audit of what each model said)
```
