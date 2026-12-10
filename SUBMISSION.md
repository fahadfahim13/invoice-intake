# Submission

- Name: Fahim Hasnain Fahad
- Submission date (YYYY-MM-DD): <!-- FILL IN -->
- Hours actually spent: about 8 hours of my own time over 2 days: research (the brief, the API, Japanese invoice rules, model options), reviewing and testing the build, reviewing the code and this write-up, checking the labelled set, and the demo. Claude Code did most of the coding.
- Repository / how to run it: https://github.com/fahadfahim13/invoice-intake. `pip install -r requirements.txt` then `python run.py --reset`. No API key is needed: recorded model responses are replayed. Demo video (3 min): https://www.loom.com/share/82d10dbccbd54793beada16b5a66b0cf and `docs/screenshots/`. `.github/workflows/ci.yml` runs every test, the full batch and the evaluation on Python 3.9 and 3.12.

## 1. Understanding the request

**The problem the client described:** staff type every invoice by hand, month-end means
overtime, and a typo nearly caused a double payment.

**The problem I set out to solve:** the real cost is trust, not typing. A tool that types
faster but sometimes books a wrong amount, a wrong supplier or the same invoice twice makes
things worse: staff must then re-check everything.

So the goal is: **every invoice ends in one clear state, and nothing is registered unless
every check passes or a person approves it.**

| State | Meaning | Samples |
|---|---|---|
| Registered automatically | All checks pass (section 5) | 8 of 12 |
| Duplicate, not posted | Same supplier + invoice number already registered or in the batch | 07 |
| Needs review, with the reason | Any check fails. Nothing is guessed or "fixed" | 08, 09, 10 |

Staff stop typing and handle only exceptions. Each one shows the image, the extracted entry
and a one-line reason.

## 2. What you would have asked the client

| What you wanted to ask | The assumption you made | Why |
|---|---|---|
| Do we follow a handwritten note (08: "→3/15 に変更")? | No. Keep printed values; send to review with the note shown. | Only the issuer can correct an invoice. A guessed due date or bank account is a payment risk. |
| If the total does not add up (09: 134,088 + 13,408 = 147,496, printed 147,497), which amount do we book? | Neither. Review, and ask the supplier. | The API rejects the printed figures. A computed figure is not what the invoice says. |
| Who may add a new supplier (10)? | Not this tool. It stops and says why. | Suppliers created from invoices are a known fraud path. |
| How do we identify a supplier? | T-number (登録番号) and printed name or alias must give the same partner. | Names vary (06 uses an alias). Two signals make a wrong supplier unlikely. |
| Is "same supplier + same number" the only duplicate rule? | No. Same supplier + total + issue date with a different number is also flagged. | The incident was a typo, and a typo in the number defeats the API's check. |
| Can bank details change between invoices? | Only after a phone check. A change goes to review. | Changed bank details is the most common invoice fraud. |
| May invoice images go to a cloud LLM? | Yes, for this prototype. | Must be confirmed for production (section 7). The provider is one config value. |
| Volume and arrival? | Files in a folder; ~1,000 per month. | Ingestion is plumbing; the decision logic is the same. |

## 3. Scoping decisions

**What you built**

1. **Extraction that separates reading from interpreting.** The model copies what is printed
   as strings ("△30,000", "令和8年2月5日"). Code converts them to integers, ISO dates and tax
   codes. Models read layouts well; code does arithmetic and era dates without error.
2. **Checks that decide automation** (section 5).
3. **Duplicate protection:** exact and near duplicates, file-hash idempotency, a
   `GET /invoices` before each POST, and a reconcile step on every run.
4. **Registration.** Any API refusal goes to review. A POST is never retried with changed numbers.
5. **Review screen:** image beside the editable entry, the reasons, both models' reading of any
   handwriting, a live "will the API accept this?" check, approve/reject with a name, and an
   audit trail. Approve re-runs the duplicate and supplier checks.
6. **Evaluation and tests:** a labelled set of the 12 invoices, per-model field scoring, 35
   tests, and CI on Python 3.9 and 3.12.

**What you left out, and why**

- **Inbox/scanner ingestion, scheduling, logins:** they do not test whether the approach works.
- **A Japanese UI:** needed for real users; about one day of work, not a design question.
- **Model "confidence" scores:** self-reported confidence is unreliable. Here, low confidence
  means a check failed or the two models disagree. Both are measurable.
- **Learning from corrections:** the audit trail stores them; using them comes later.
- **A bank-account master:** the partner master has none, so bank lines are compared with the
  supplier's previous invoice only.

Beyond a strict 8-hour cut: the second model, the bank and addressee checks, and review-screen
hardening. In 8 hours I would ship one model, the code checks, duplicates, registration and a
basic review screen.

## 4. Design and technology choices

```
file -> page images (200 dpi)       [PDF text layer kept aside, for checking only]
     -> model A gemini-3.1-flash-lite  } in parallel, JSON schema enforced,
     -> model B qwen3-vl-235b          } every response recorded
     -> code: dates (令和), amounts (△), tax codes
     -> checks -> pass: POST /invoices -> REGISTERED   (refusal -> review)
               -> duplicate: not posted
               -> else: review screen -> approve -> checks again -> POST
```

- **Vision LLM, not template OCR.** Every supplier has its own layout; the samples include a
  rotated scan, a two-page table, era dates, a discount line and handwriting. Template OCR needs
  one template per supplier. I did not test a dedicated invoice-OCR service; it would still need
  the same checks.
- **OpenRouter:** one key, many model families, cost reported per call.
- **Model A is small and cheap.** It scored 12/12 on every field. The checks protect the money,
  not the model size.
- **Model B is from a different family,** so the two are less likely to make the same mistake. I
  first tried `qwen3-vl-30b`; it got 5 of 12 invoices wrong in the evaluation, so I changed to
  the 235b model.
- **The PDF text layer is not in the prompt.** It stays an independent check on the reading.
- **Record and replay** of model responses: re-runs cost nothing, reviewers need no key, and
  each entry links to the exact model output behind it.
- **Python stdlib + PyMuPDF + SQLite.** One command, one pip package. FastAPI/React/Postgres
  would add setup for the evaluator and nothing for this test.

## 5. How you used AI, and how you checked it

**What you delegated to AI**

- *In the product:* reading the invoices, only. The prompt says: copy what is printed; do not
  calculate, correct or guess. Handwriting comes back as a separate list with the field it
  would change.
- *In building it:* Claude Code wrote much of the code, tests and review screen, and reviewed
  the result as a code reviewer and as a test user. I made the decisions on scope, the
  automation boundary and the checks, and I checked the code.

**How you verified the output**

An invoice is registered automatically only if all of these pass:

- All required fields read, including the tax amount.
- quantity × unit price = amount; lines add up to 小計; 小計 + tax = 合計; header box = 合計.
- Tax per code with the API's rule (floor per code) equals the printed tax.
- Due date is not before issue date.
- T-number and name or alias give the same partner.
- Addressed to サンプル商事; bank line unchanged since the supplier's last invoice.
- No handwritten correction.
- Text PDFs: T-number, invoice number, subtotal, tax, total and line amounts appear in the text layer.
- Model B agrees on T-number, invoice number, dates, subtotal, tax, total and line amounts.
- No exact or near duplicate.

Labelled set: the expected entry and routing for all 12 invoices, drafted with AI reading the
images and checked by me against each image. <!-- FILL IN: do this check before sending, or reword so it is true. -->
`eval/evaluate.py` scores each model on every header field, the supplier and every line
(numbers and descriptions): both score 12/12 on all. Routing is 12/12, and no invoice is
registered with a wrong field. CI fails if any of this changes.

The limit: 12 invoices is a smoke test, not a measurement. If both models misread the same date
the same way, no check above catches it; sampling and reconciliation must (section 7).

**A case where the AI got it wrong**

Invoice 08 has a red handwritten note across the bank-account line: an arrow, "3/15" and
"に変更" (change to). Model A read it as a bank-account change to 1234565. Model B read it as a
due-date change to 3/15. Had the system applied handwritten corrections, model A's reading
would have changed where the money goes. Because handwriting always goes to review, a person
saw both readings next to the image. Models are good at noticing handwriting and unreliable at
interpreting it.

AI review of my own build found a bigger problem: at first, approve ran none of the batch
checks. In testing, invoice 01 was approved again with the number typed as `YM-2026-01O7`
(letter O) and was registered: the CEO's incident, through my own screen. Approve now re-runs
the duplicate and supplier checks, and that case is a regression test.

## 6. Integrating with the accounting system

- **Constraints met before the call:** ISO dates (令和8年 → 2026), integer yen (△ → a negative
  line), a tax code per line, partner codes from the master only, and a unit on every line
  (式 when empty).
- **Tax:** the API recomputes it (floor per code). The same rule runs locally first, so a
  mismatch goes to review instead of failing at the API.
- **No idempotency key in the API:** the pipeline never retries a POST, keys each file by hash
  and checks `GET /invoices` first. Re-running registers nothing twice (tested). If the
  in-memory API restarts, reconcile moves the lost entries back to review.

| Invoice | Result | How you handled it |
|---|---|---|
| 01, 02, 03, 05 | Registered | 02: 26 lines over two pages. 03: mixed 8%/10%; 8% of 75,840 = 6,067.2 → 6,067 |
| 04 | Registered | Handwritten 受領 stamp shown as information, not used as data |
| 06 | Registered | Alias ヤマダ製作所; T-number and alias both give P-1001 |
| 11 | Registered | 令和8年 dates converted in code |
| 12 | Registered | △30,000 discount registered as a −30,000 line |
| 07 | Not posted | Re-scan of 01 (P-1001 / YM-2026-0107), caught before the POST |
| 08 | Review | Handwritten correction; models disagree. Printed values kept until the supplier confirms |
| 09 | Review | Total ≠ subtotal + tax by ¥1 (API: AMOUNT_MISMATCH). Reject; ask for a corrected invoice |
| 10 | Review | 新星ロジスティクス (T9090009000909) not in the master. Register the supplier first, then approve |

## 7. Cost, limits, and risk in production

- **Cost per invoice** (and what makes it up): **about $0.0036** in model calls, measured on the
  12 samples ($0.043 total): model A $0.0017, model B $0.0019. Most tokens are the page image;
  the two-page invoice cost about $0.01.
- **Monthly cost at 1,000 invoices per month**: **about $4** in model calls, plus a small server
  or the office PC. Staff time on reviews costs more. 3 of 12 samples went to review, but the
  samples were chosen to contain problems; the real rate must be measured.
- **Processing time per invoice**: about 12 s median with both models in parallel (max 39 s).
- **Where this breaks first**:
  1. The partner master: every new supplier goes to review, so the queue grows there first.
  2. Long or poor scans: more model disagreement, so more reviews (not more errors).
  3. Provider outages at month-end: files are marked FAILED and retried on the next run; a
     fallback model is the next step.
  4. Data governance: images go through OpenRouter to model providers. The client must approve
     this under APPI, or use a Japan-region or local model.
- **How you would find out if something was registered incorrectly**: each entry keeps the file
  hash, both model readings, the checks passed and who approved it. Monthly: reconcile totals per
  supplier against statements and the payment run, and check a 5% sample of automatic
  registrations against the images. Reviewer corrections become new labelled examples.

## 8. What you would do with another 8 hours

1. **Japanese review screen and supplier onboarding** (invoice 10), with the T-number checked
   against the National Tax Agency's public registry. Staff time is spent in review, so the
   saving is won or lost there.
2. **A larger evaluation set** from real invoices and corrections. I would not widen automation
   before measuring on a few hundred.
3. **Ingestion and daily reconciliation:** process files from the scanner folder or mailbox as
   they arrive, and compare the local queue with `GET /invoices` daily.
