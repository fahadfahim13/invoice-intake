# Submission

- Name: Fahim Hasnain Fahad
- Submission date (YYYY-MM-DD): <!-- FILL IN -->
- Hours actually spent: <!-- FILL IN -->
- Repository / how to run it: <!-- repo URL -->  ·  `pip install -r requirements.txt && python run.py --reset` (no API key needed: recorded model responses are replayed; see README). Screenshots: `docs/screenshots/`

## 1. Understanding the request

**What the client described:** staff type every supplier invoice into the accounting system
by hand; month-end close means overtime; a typo nearly caused a double payment. "Can AI read
the invoices and enter them?"

**What I decided the real problem is:** the cost is not typing, it is *trust*. The CEO's own
example is a payment error, not slowness. A system that types faster but sometimes enters a
wrong amount, a wrong supplier or the same invoice twice makes the problem worse, because
staff would have to re-check everything and the time saving disappears.

So I built for this outcome: **every invoice ends in one of three clear states, and nothing
wrong is ever registered without a person seeing it.**

| State | Meaning | On the samples |
|---|---|---|
| Registered automatically | The document agrees with itself, with the partner master, with the accounting system's tax rule, and with a second independent reading | 8 of 12 |
| Duplicate, not posted | Same supplier + invoice number already registered or already in the batch | 1 (07 = re-scan of 01) |
| Needs review, with the reason | Anything else. Nothing is guessed or "fixed" | 3 (08, 09, 10) |

Staff stop typing; they only handle exceptions, and each exception arrives with the image,
the extracted entry and a one-line reason. Duplicate detection is a first-class feature,
because that is the incident the CEO mentioned.

## 2. What you would have asked the client

| What you wanted to ask | The assumption you made | Why |
|---|---|---|
| Is a handwritten note on an invoice (08: "→3/15 に変更") an instruction we should follow? | No. Keep the printed value and send the invoice to review with the note shown. | Under the qualified-invoice system the issuer corrects an invoice, not the recipient. The note could also be a staff memo. Guessing a due date (or a bank account) is a payment risk. |
| When the supplier's printed total does not add up (09: 134,088 + 13,408 = 147,496, printed 147,497), do we pay the printed amount or the computed one? | Neither, automatically. Review, and confirm with the supplier. | The API would reject the printed figures; registering the computed figures silently means paying an amount nobody on the invoice agreed to. A ¥1 difference is small, but the rule must work for large differences too. |
| Who may add a new supplier to the partner master (10: 新星ロジスティクス)? | Not this tool. It stops and says the supplier must be registered first. | Creating suppliers from invoices is a classic invoice-fraud path. The API also cannot do it. |
| Which signal should identify a supplier? | The 登録番号 (T-number) and the printed name/alias must both point to the same partner. Either alone → review. | The T-number is a hard key, names vary (06 prints the alias ヤマダ製作所). Two independent signals make a wrong-supplier entry very unlikely. |
| Is "same supplier + same invoice number" the only duplicate rule you care about? | No. I also flag same supplier + same total + same issue date with a different number. | The incident was a typo. A typo in the invoice number defeats the API's own duplicate check. |
| May invoice images be sent to a cloud LLM? | Yes for this prototype, through a paid API that does not train on inputs. | Must be confirmed before production; the code isolates the model behind one function, so a different provider or a local model is a config change. |
| How do invoices arrive, and in what volume? | Files in a folder; ~1,000 per month for the cost estimate, peaking at month-end. | Email/scan-folder ingestion is plumbing; the decision logic is the same. |
| Should clean invoices be registered directly, or only prepared as drafts? | Registered directly. | The API has no draft state, and "something working" was the ask. The review screen and audit trail give the control. |
| Are tax codes other than 10% / 8% possible (exempt, non-taxable)? | No, only T10/T08 (what the API offers). Anything else goes to review. | The API rejects other codes anyway. |
| Can a supplier's bank details change from one invoice to the next? | Only with a phone confirmation. The bank line (お振込先) is read and a change against the supplier's previous invoice goes to review. | Changed bank details on a genuine-looking invoice is the most common invoice fraud, and the payment run, not the accounting entry, is where the money leaves. |
| Are invoices always addressed to us? | They must be. One not addressed to サンプル商事 (御中) goes to review. | Misdirected mail or a group company's invoice must not be booked as ours. |
| Does a "receipt" stamp (04: 受領 1/20 経理) matter? | It is information, not data. It does not block automation. | It does not change what is owed or when. |

## 3. Scoping decisions

**What you built**

In priority order (the order I built it):

1. **Extraction that separates reading from interpreting.** The model transcribes what is
   printed (strings, as printed: "△30,000", "令和8年2月5日", "¥240,900"). Code turns that into
   integers, ISO dates and tax codes. Models are good at reading Japanese layouts and bad at
   arithmetic and era conversion; code is the opposite.
2. **Verification that decides automation** (`intake/validate.py`): completeness; line math
   (qty × price = amount); lines sum to 小計; 小計 + 税 = 合計; header box = 合計; tax per code
   recomputed with the API's own rule (floor per code); due ≥ issue; supplier by T-number and
   name; handwriting classified and any correction blocks; for text PDFs every number must
   exist in the text layer; a second model from a different family must agree on number,
   dates, subtotal, tax, total and line amounts.
3. **Duplicate protection:** exact (API + batch), near-duplicate, idempotent re-runs (file hash),
   a GET before POST, and a reconcile step that compares the local queue with the accounting
   system on every run.
4. **Registration** with each API refusal mapped back into the review queue, never retried with
   altered numbers.
5. **Review screen**: invoice image beside the editable entry, the reasons, both models'
   readings of any handwriting, a live "will the accounting system accept this?" check,
   approve/reject with reviewer name and a reason, and an audit trail of every change.
   **The human path is held to the same rules as the automatic one:** on approve, the
   duplicate checks run again on the edited entry, the chosen supplier must carry the
   登録番号 printed on the invoice, and any warning needs an explicit override with a note.
   Only items waiting for review can be decided; a refused edit never locks an invoice.
6. **Evaluation harness** with a labelled set of the 12 invoices, and tests (unit + end-to-end
   against the real mock API).

**What you left out, and why**

- **Inbox/scan-folder ingestion, scheduling, user login.** Plumbing; zero information about
  whether the approach works.
- **Japanese UI.** The screen is in English for the evaluators. For the real users it must be
  Japanese; that is a day of work, not a design question.
- **Confidence scores from the model.** I do not trust a model's self-reported confidence, so I
  did not build on it. "Low confidence" here means *a deterministic check failed or two models
  disagree*, which is measurable.
- **Learning from reviewer corrections.** The audit trail records every change (the data needed
  for it), but closing the loop is a later step.
- **Supplier-specific rules** (e.g. a supplier that always rounds up). Only worth it with more data.
- **Bank-account master.** The partner master has no bank data, so a bank change is detected
  only against the supplier's previous invoice in this tool, not against a verified record.

## 4. Design and technology choices

```
 file (pdf/jpg) ─► load: page images (200 dpi) + PDF text layer if any
        │
        ├─► model A: google/gemini-3.1-flash-lite  ─┐  transcribe only:
        └─► model B: qwen/qwen3-vl-235b (other family)┘  strings as printed, handwriting listed separately
                                │  (JSON schema enforced; every response recorded)
                                ▼
                 code: parse dates (incl. 令和), amounts (incl. △), tax codes
                                ▼
      checks: arithmetic · API tax rule · dates · supplier (T-no + name) · addressed to us
              · bank line unchanged · handwriting · text layer · model A vs model B
              · duplicates (exact + near)
                                ▼
        all pass ──► POST /invoices ──► REGISTERED  (refusal ─► review)
        duplicate ─► not posted
        anything else ─► NEEDS_REVIEW ─► review screen ─► person edits/approves ─► POST
                                         (every step in the SQLite audit trail)
```

**Choices, and what I decided against**

- **Vision LLM, not OCR + rules.** Layouts differ per supplier, there are rotated scans, a
  two-page table, an era date, a △ discount and handwriting. Template OCR breaks on each new
  supplier. Against: a dedicated invoice-OCR service (e.g. Azure Document Intelligence) —
  strong on Western invoices, weaker and pricier on Japanese layouts, and it still needs every
  check above.
- **Models via OpenRouter**: one key, many model families, per-call cost reported. Primary
  `google/gemini-3.1-flash-lite` (~$0.0016/invoice measured); second opinion
  `qwen/qwen3-vl-235b-a22b-instruct` (~$0.0017). I chose a *different family* for the second
  reading because two models from one family tend to make the same mistake. I first tried
  `qwen3-vl-30b` as the second reader; the evaluation showed it too weak (5 of 12 line tables
  wrong), so I replaced it — the measurement, not taste, made the choice. I decided against a
  large model as primary: the cheap one scored 12/12 on the labelled set, and the checks, not
  model size, are what protect the money.
- **PDF text layer is used as a check, not as the source.** The three text PDFs have a text
  layer; its reading order is scrambled, but its characters are exact, so any number the model
  reports must exist there.
- **Record/replay of model responses.** Re-runs cost nothing, reviewers can run it without a
  key, and each entry can be traced to the exact model output it came from.
- **Python stdlib + PyMuPDF only; SQLite; stdlib HTTP server for the review screen.** It runs
  with one command on any machine with Python 3.9+. Against: FastAPI/React/Postgres — nicer, but
  more setup for the evaluator and nothing they would learn from it.

## 5. How you used AI, and how you checked it

**What you delegated to AI**

- *In the product:* reading the invoices — but only transcription. The prompt says "copy what
  is printed, do not calculate, do not correct, do not guess", asks for every number as a
  string exactly as printed, and asks for handwriting as a separate list with its kind and
  which field it would change. A strict JSON schema enforces the shape.
- *In building it:* I used Claude Code as a pair programmer for code, tests and the review
  screen, and as independent reviewers (a code reviewer, a product-manager review that drove the
  review screen through its API, and an "interviewer" review of this document). I made the
  decisions on scope, the automation boundary and the checks; I read and corrected the code.

**How you verified the output**

- The model never produces a number the system uses directly: code parses every string, and
  the invoice must agree with itself (line math, sums, tax per code, header box).
- Two different model families read every page; payee, amounts and dates must agree.
- For text PDFs, the text layer must contain every number the model read.
<!-- FAHIM: before sending, check eval/ground_truth.json against the 12 images yourself; the labels were drafted with AI reading the images. Then keep or reword the next bullet so it is literally true. -->
- A labelled set: all 12 invoices (header, every line, expected routing), drafted with AI
  reading the images and then checked by me against each image, field by field, and
  `eval/evaluate.py` scores each model field by field. Result on the samples: primary 12/12 on
  every field and every line; second model 12/12; routing 12/12; wrong registrations 0. The
  end-to-end test fails if any registered entry differs from the label.
- Honest limit: 12 invoices is a smoke test, not a measurement. The checks matter more than
  the score; the score will drop on new suppliers, and the checks are what keep that from
  becoming a wrong payment.

**A case where the AI got it wrong**

Invoice 08 has a red handwritten note: an arrow, "3/15", and "に変更" (change to), written
across the bank-account line next to the due date. The primary model reported it as a
*bank-account* correction ("5 に変更", proposing account 1234565). A plausible reading is a due
date change to 3/15. If the system had applied handwritten corrections, it would have
changed the payee's account number — the worst possible error. Because any handwritten
correction blocks automation and the printed values are kept, the invoice went to review with
the note shown next to the image. The second model read the same mark as a due-date change to
3/15; the system now raises that disagreement explicitly and shows both readings, so the
reviewer is not anchored on the first one. The lesson I designed for: models are good at
*noticing* handwriting and unreliable at *interpreting* it.

**Where AI review changed the design.** I ran AI reviewers against my own build (a code
reviewer, and a product-manager persona that drove the review screen through its API). The
PM review reproduced the CEO's incident *through my review screen*: it pasted invoice 01's
content onto another item with the number typed as `YM-2026-01O7` (letter O) and it was
registered — every check ran in the batch, none on the human path. It also booked invoice 10
to a different supplier by picking it from the list. I treated both as the most important
findings of the project: the approve path now re-runs the duplicate and supplier checks,
and each scenario is a regression test (`tests/test_review_server.py`). I did not accept
every finding as-is: e.g. I kept invoices with a handwritten note in review rather than
trying to "apply" the second model's reading.

A second example from the evaluation: `qwen3-vl-30b` returned invoice 11's two lines in swapped
order, and on another invoice labelled printed text (the bank-transfer line) as "handwriting".
The first made me compare line amounts as a set rather than by position; the second made me count
only explicit *corrections* from the second model, so a noisy second reader cannot flood the queue.

## 6. Integrating with the accounting system

- **Constraints handled in code, before the call:** ISO dates (incl. Reiwa → 2026), integer yen
  (△ → negative line, which the API accepts), rate → tax code per line (from the line's 税率
  column, or the single tax row), partner code only from the master, `unit` always present
  (式 when the cell is empty).
- **The API recomputes tax (floor per code).** I run the same rule locally first. If the
  supplier's printed tax differs, it goes to review instead of being refused at the API — and
  the review screen shows the API's expected numbers before anyone presses Register.
- **Duplicates:** the API refuses supplier + number duplicates, but I check before posting
  (the GET also catches entries made by hand in the system) so a duplicate is a clean,
  explained state, not an error.
- **The API has no idempotency key or draft state.** So the pipeline never retries a POST, keys
  every file by content hash, and re-checks GET /invoices before each post. Re-running the batch
  registers nothing twice (tested).

| Invoice | Result | How you handled it |
|---|---|---|
| 01, 02, 03, 05 | Registered | 02: 26 lines over two pages; 03: mixed 8%/10% with per-code rounding (8% of 75,840 = 6,067.2 → 6,067) |
| 04 | Registered | Handwritten 受領 stamp recognised as a receipt stamp, shown as info, not used as data |
| 06 | Registered | Supplier printed as alias ヤマダ製作所; T-number + alias both → P-1001 |
| 11 | Registered | Reiwa dates 令和8年 converted in code |
| 12 | Registered | △30,000 discount registered as a −30,000 line; totals recompute exactly |
| 07 | Not posted (duplicate) | Re-scan of 01 (YM-2026-0107, P-1001), detected before the POST |
| 08 | Review | Handwritten correction; model A reads it as a bank-account change, model B as due date → 3/15. Both readings shown; printed values kept until a person confirms with the supplier |
| 09 | Review | Printed total ≠ subtotal + tax by ¥1; the API would answer AMOUNT_MISMATCH. Confirm with supplier, then register through the review screen |
| 10 | Review | 新星ロジスティクス (T9090009000909) not in the partner master → PARTNER_NOT_FOUND. Register and vet the supplier first, then approve |

## 7. Cost, limits, and risk in production

- **Cost per invoice** (and what makes it up): about **$0.0035** in model calls, measured on the
  12 samples ($0.043 for all 12; primary ~$0.0016 + second opinion ~$0.0019; ~3k input tokens,
  mostly the page image, ~0.6k output). The real cost is human time: a review item takes a person maybe 1–3
  minutes against an estimated 3–5 minutes to type an invoice by hand (my assumption, not measured).
- **Monthly cost at 1,000 invoices per month**: **~$3–5** in model calls (long multi-page
  invoices cost more). Hosting is a small VM or the existing office PC. If 25% go to review
  (as here), staff handle ~250 exceptions instead of typing 1,000 invoices.
- **Processing time per invoice**: ~7 s primary + ~20 s second model when run one after
  the other; ~20 s if both run in parallel (easy change). 1,000 invoices in a month-end batch
  is a few hours unattended, or near real time if invoices are processed as they arrive.
- **Where this breaks first**:
  1. *The partner master.* Every new supplier, and every supplier whose name or T-number on the
     invoice differs from the master, goes to review. That is correct, but it is where the
     queue will grow first.
  2. *The second-model check on long or messy scans* — the more lines, the more chances for a
     disagreement that is the second model's mistake. Review rate goes up, not error rate.
  3. *Provider rate limits and outages at month-end.* Needs a queue with back-off and a fallback
     model; the pipeline already marks such files FAILED and retries them on the next run.
  4. *The mock API keeps data in memory.* After a restart, the local queue still says
     "registered". In production the accounting system is the source of truth: a reconciliation
     job compares the two daily.
- **How you would find out if something was registered incorrectly**: every entry stores the
  source file hash, both model transcriptions, the checks that passed and who approved it.
  Monthly: reconcile registered totals per supplier against supplier statements (請求明細) and
  the payment run, and spot-check a 5% sample of automatic registrations against the images.
  Every reviewer correction is a labelled example: when the correction rate on any field
  rises, the evaluation set and the prompt are updated before the next month-end.

## 8. What you would do with another 8 hours

1. **Japanese review screen + supplier-onboarding path** (for invoice 10): the reviewer can
   request "add supplier" with the T-number pre-filled, checked against the National Tax
   Agency's public qualified-invoice registry. The review queue is where staff spend their
   time, so this is where the time saving is won or lost.
2. **Grow the evaluation set from real corrections and add new layouts** (more scans, faxes,
   long tables). 12 samples cannot show the real error rate; I would not widen automation
   (e.g. accept supplier rounding differences) before measuring on a few hundred invoices.
3. **Ingestion and daily reconciliation**: watch the scan folder / mailbox, process on arrival
   instead of at month-end, and compare the local queue with GET /invoices every day so a
   restart or a manual entry never leaves the two out of step.
