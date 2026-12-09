# Submission

- Name: Fahim Hasnain Fahad
- Submission date (YYYY-MM-DD): <!-- FILL IN -->
- Hours actually spent: <!-- FILL IN -->
- Repository / how to run it: <!-- repo URL -->. `pip install -r requirements.txt` then `python run.py --reset`. No API key is needed: the recorded model responses are replayed. Screenshots are in `docs/screenshots/`.

## 1. Understanding the request

**The problem the client described:** staff type every invoice by hand. Month-end close
means overtime. A typo nearly caused a double payment.

**The problem I set out to solve:** the real cost is trust, not typing. The CEO's example is
a payment error. A tool that types faster but sometimes books a wrong amount, a wrong supplier
or the same invoice twice makes this worse, because staff must then re-check everything.

So the goal is: **every invoice ends in one clear state, and nothing is registered unless
every check passes or a person approves it.**

| State | Meaning | Samples |
|---|---|---|
| Registered automatically | All checks pass (section 5) | 8 of 12 |
| Duplicate, not posted | Same supplier and invoice number already registered or already in the batch | 07 (re-scan of 01) |
| Needs review, with the reason | Any check fails. Nothing is guessed or "fixed" | 08, 09, 10 |

Staff stop typing. They handle only the exceptions, and each one shows the image, the
extracted entry and a one-line reason. Duplicate protection is a main feature, because it is
the incident the CEO named.

## 2. What you would have asked the client

| What you wanted to ask | The assumption you made | Why |
|---|---|---|
| Do we follow a handwritten note on an invoice (08: "→3/15 に変更")? | No. Keep the printed values and send it to review with the note shown. | The issuer corrects an invoice, not the recipient. The note can be a staff memo. A guessed due date or bank account is a payment risk. |
| If the printed total does not add up (09: 134,088 + 13,408 = 147,496, printed 147,497), which amount do we book? | Neither automatically. Review, and ask the supplier. | The API rejects the printed figures. Booking a computed figure means paying an amount that is not on the invoice. |
| Who may add a new supplier to the partner master (10)? | Not this tool. It stops and says the supplier must be registered first. | Creating suppliers from invoices is a known fraud path. The API cannot do it anyway. |
| How do we identify a supplier? | The 登録番号 (T-number) and the printed name or alias must point to the same partner. If only one matches, a person decides. | Names vary (06 prints the alias ヤマダ製作所). The T-number is a hard key. Two signals make a wrong supplier unlikely. |
| Is "same supplier + same invoice number" the only duplicate rule? | No. Same supplier + same total + same issue date with a different number is also flagged. | The incident was a typo. A typo in the number defeats the API's duplicate check. |
| Can bank details (お振込先) change between invoices? | Only after a phone check. A change against the supplier's previous invoice goes to review. | Changed bank details is the most common invoice fraud. |
| May invoice images go to a cloud LLM? | Yes for this prototype. | Must be confirmed before production (see section 7). The model sits behind one function, so another provider or a local model is a config change. |
| How do invoices arrive, and how many? | Files in a folder; about 1,000 per month for the cost estimate. | Email or scanner ingestion is plumbing. The decision logic is the same. |

## 3. Scoping decisions

**What you built**

In the order I built it:

1. **Extraction that separates reading from interpreting.** The model copies what is printed,
   as strings ("△30,000", "令和8年2月5日"). Code converts them to integers, ISO dates and tax
   codes. Models read layouts well; code does arithmetic and era dates without error.
2. **Checks that decide automation** (`intake/validate.py`). Listed in section 5.
3. **Duplicate protection.** Exact and near-duplicate checks, a file hash so a re-run posts
   nothing twice, a `GET /invoices` before each post, and a reconcile step on every run.
4. **Registration.** Each API refusal goes back to the review queue. A POST is never retried
   with changed numbers.
5. **Review screen.** The image beside the editable entry, the reasons, both models' reading
   of any handwriting, a live "will the API accept this?" check, approve or reject with a
   name, and an audit trail. Approving runs the duplicate and supplier checks again on the
   edited entry, so the human path cannot skip them.
6. **Evaluation and tests.** A labelled set of the 12 invoices, a script that scores each
   model field by field, and 35 tests (rules, end-to-end against the real mock API, and the
   review screen).

**What you left out, and why**

- **Inbox or scanner ingestion, scheduling, logins.** They tell us nothing about whether the
  approach works.
- **A Japanese UI.** The screen is in English for this review. Real users need Japanese.
  This is about one day of work, not a design question.
- **Model "confidence" scores.** A model's self-reported confidence is not reliable. Here,
  "low confidence" means a code check failed or the two models disagree. Both are measurable.
- **Learning from corrections.** The audit trail stores every correction, so the data exists.
  Using it is a later step.
- **A bank-account master.** The partner master has no bank data, so a bank change is
  compared only with the supplier's previous invoice in this tool.

Some of what I built goes past a strict 8-hour cut: the second model, the bank and addressee
checks, and hardening the review screen. If I had to fit 8 hours, I would ship one model,
the code checks, duplicates, registration and a basic review screen, and list the rest here.
<!-- FILL IN: one honest sentence on hours, e.g. "This took about N hours; the items above are the part beyond 8." -->

## 4. Design and technology choices

```
file (pdf/jpg) -> page images (200 dpi) [+ PDF text layer, kept aside for checking]
   -> model A google/gemini-3.1-flash-lite      } in parallel, JSON schema enforced,
   -> model B qwen/qwen3-vl-235b (other family) } every response recorded
   -> code: dates (incl. 令和), amounts (incl. △), tax codes
   -> checks -> all pass: POST /invoices -> REGISTERED (refusal -> review)
             -> duplicate: not posted
             -> anything else: review screen -> person approves -> checks again -> POST
```

**Choices, and what I decided against**

- **A vision LLM, not template OCR.** Every supplier has a different layout. The samples have
  a rotated scan, a two-page table, era dates, a discount line and handwriting. Template OCR
  needs a new template per supplier. I did not test a dedicated invoice-OCR service; it would
  still need all of the checks below.
- **OpenRouter.** One key, many model families, cost reported per call.
- **Primary model `gemini-3.1-flash-lite`.** Cheap, reads Japanese well, and scored 12/12 on
  every field of the labelled set. A bigger model was not needed: the checks protect the
  money, not the model size.
- **Second model from a different family.** Two models from one family tend to make the same
  mistake. I first tried `qwen3-vl-30b`. The evaluation showed 5 of 12 invoices wrong, so I
  changed to `qwen3-vl-235b`. The measurement made the choice.
- **The PDF text layer is not given to the model.** The three text PDFs have exact characters
  in their text layer. Keeping it out of the prompt makes it an independent check.
- **Record and replay of model responses.** Re-runs cost nothing, reviewers need no key, and
  each entry links to the exact model output behind it.
- **Python standard library + PyMuPDF, SQLite, a stdlib web server.** One command on any
  machine with Python 3.9+ and one pip package. I decided against FastAPI/React/Postgres: more
  setup for the evaluator and nothing gained for this test.

## 5. How you used AI, and how you checked it

**What you delegated to AI**

- *In the product:* reading the invoices, and only that. The prompt says: copy what is
  printed, do not calculate, do not correct, do not guess. Every number comes back as a string
  as printed. Handwriting comes back as a separate list: its text, what it is near, its kind,
  and which field it would change.
- *In building it:* I used Claude Code to write code, tests and the review screen, and to
  review the result as a code reviewer and as a user testing the review screen. I made the
  decisions on scope, the automation boundary and the checks, and I checked the code.

**How you verified the output**

An invoice is registered automatically only if all of these pass:

- Every required field was read, including the tax amount.
- Line math: quantity × unit price = amount. Lines add up to 小計. 小計 + tax = 合計. The
  header box equals 合計.
- Tax per code with the API's own rule (floor per code) equals the printed tax.
- Due date is not before issue date.
- Supplier: T-number and name or alias point to the same partner.
- The invoice is addressed to サンプル商事, and the bank line has not changed since the
  supplier's last invoice.
- No handwritten correction.
- For text PDFs: the T-number, invoice number, subtotal, tax, total and line amounts all
  appear as whole values in the text layer.
- Model B agrees with model A on supplier T-number, invoice number, dates, subtotal, tax,
  total and line amounts. A field model B cannot read also goes to review.
- No exact or near duplicate.

Labelled set: the expected entry and routing for all 12 invoices, drafted with AI reading the
images and checked by me against each image. <!-- FILL IN: do this check before sending, or reword this sentence so it is true. -->
`eval/evaluate.py` scores each model on every header field, the supplier, and every line
(numbers and descriptions). Both models score 12/12 on all of them. Routing is 12/12, and no
invoice is registered with a wrong field.

The limit: 12 invoices is a smoke test, not a measurement. The checks matter more than the
score. If both models misread the same date in the same way, nothing above catches it; only
sampling and reconciliation would (section 7).

**A case where the AI got it wrong**

Invoice 08 has a red handwritten note across the bank-account line: an arrow, "3/15" and
"に変更" (change to). Model A read it as a bank-account change to 1234565. Model B read it as
a due-date change to 3/15. If the system applied handwritten corrections, model A's reading
would change where the money goes. Because any handwritten correction goes to review, and the
two readings disagree, the invoice went to a person with both readings shown next to the
image. Models are good at noticing handwriting and unreliable at interpreting it.

The AI review of my own build found a bigger problem. At first, the approve button ran none
of the batch checks. In testing, invoice 01's content was approved a second time with the
number typed as `YM-2026-01O7` (letter O), and it was registered: the CEO's incident, through
my own screen. Invoice 10 could also be booked to another supplier. Now approve re-runs the
duplicate and supplier checks, and each case is a regression test.

## 6. Integrating with the accounting system

- **Constraints met in code before the call:** ISO dates (令和8年 → 2026), integer yen (△ → a
  negative line, which the API accepts), a tax code per line (from the line's 税率 column or
  the single tax row), a partner code from the master only, and a unit on every line (式 when
  the cell is empty).
- **The API recomputes tax (floor per code).** The same rule runs locally first. If the
  supplier's printed tax differs, the invoice goes to review instead of failing at the API.
- **No idempotency key or draft state in the API.** So the pipeline never retries a POST,
  keys every file by hash, and checks `GET /invoices` first. Re-running the batch registers
  nothing twice (tested). If the in-memory API restarts, the reconcile step moves entries it
  no longer has back to review.

| Invoice | Result | How you handled it |
|---|---|---|
| 01, 02, 03, 05 | Registered | 02: 26 lines over two pages. 03: 8% and 10% mixed; 8% of 75,840 = 6,067.2 → 6,067 |
| 04 | Registered | Handwritten 受領 stamp shown as information, not used as data |
| 06 | Registered | Alias ヤマダ製作所; T-number and alias both give P-1001 |
| 11 | Registered | 令和8年 dates converted in code |
| 12 | Registered | △30,000 discount registered as a −30,000 line |
| 07 | Not posted (duplicate) | Re-scan of 01 (P-1001 / YM-2026-0107), found before the POST |
| 08 | Review | Handwritten correction; the two models read it differently. Printed values kept until a person confirms with the supplier |
| 09 | Review | Printed total ≠ subtotal + tax by ¥1; the API would return AMOUNT_MISMATCH. Ask the supplier for a corrected invoice; reject this one |
| 10 | Review | 新星ロジスティクス (T9090009000909) is not in the partner master (PARTNER_NOT_FOUND). Register and check the supplier first, then approve |

## 7. Cost, limits, and risk in production

- **Cost per invoice** (and what makes it up): **about $0.0036** in model calls, measured on
  the 12 samples ($0.043 in total): model A $0.0017, model B $0.0019. Most input tokens are
  the page image. Long invoices cost more (about $0.01 for the two-page one).
- **Monthly cost at 1,000 invoices per month**: **about $4** in model calls, plus a small
  server or the office PC. The larger cost is staff time on reviews. 3 of 12 samples went to
  review, but the samples were chosen to contain problems; the real rate must be measured.
- **Processing time per invoice**: about 12 seconds (median), with both models in parallel
  (model A median 3 s, model B median 10 s; maximum 39 s). 1,000 invoices take a few hours
  unattended, or seconds each if processed as they arrive.
- **Where this breaks first**:
  1. The partner master. Every new supplier, or a T-number that differs from the master,
     goes to review. That is correct, but the queue grows there first.
  2. Long or poor scans. More lines mean more chances that model B misreads. The review rate
     goes up; the error rate should not.
  3. Provider limits or outages at month-end. Files are marked FAILED and retried on the next
     run; a fallback model is the next step.
  4. Data governance. Images go through OpenRouter to the model providers. A Japanese client
     needs to approve this under APPI, check provider terms and retention, or use a
     Japan-region or local model.
- **How you would find out if something was registered incorrectly**: every entry keeps the
  source file hash, both model readings, the checks that passed and who approved it. Each
  month: reconcile totals per supplier against supplier statements and the payment run, and
  check a 5% sample of automatic registrations against the images. Each reviewer correction is
  a new labelled example; if corrections rise for a field, update the evaluation set and the
  prompt before the next month-end.

## 8. What you would do with another 8 hours

1. **Japanese review screen and a supplier-onboarding path** (invoice 10): pre-fill the
   T-number and check it against the National Tax Agency's public registry. Staff time is
   spent in the review queue, so this is where the saving is won or lost.
2. **A larger evaluation set** from real invoices and reviewer corrections. 12 samples cannot
   show the real error rate. I would not widen automation before measuring on a few hundred.
3. **Ingestion and daily reconciliation:** process files from the scanner folder or mailbox
   as they arrive, and compare the local queue with `GET /invoices` daily.
