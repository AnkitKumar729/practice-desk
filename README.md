# Practice Desk

Document intelligence for accounting practices. A firm creates a workspace per client, uploads that client's invoices, scans and agreements, and gets:

- **Extracted data with citations:** page transcription, invoice fields, parties (seller, bill-to, consignee, manufacturer, GST registrant), line items and a totals check. Every value links to the page and region it came from.
- **Background processing** with visible status (queued, processing, ready, failed), safe retries and de-duplication.
- **Questions across a client's documents**, answered only from those documents, with numbered citations, honest "not found", conflicts reported instead of resolved by guesswork, and reuse of earlier answers that is invalidated whenever the documents change.

Firms are isolated from each other, and inside a firm each client workspace is isolated: accountants see only the clients they are assigned to, client users see only their own workspace.

**Live demo:** https://practice-desk-production-213c301e.up.railway.app

### Demo accounts

All five use the same password, which is given in the submission form (it is not stored in this repository).

| Email | Person | Firm | Role | Can open |
|---|---|---|---|---|
| owner@harbourfinch.test | Mira Shah | Harbour & Finch | Owner | All three clients, and the firm page (clients, accountant assignments, invites) |
| asha@harbourfinch.test | Asha Rao | Harbour & Finch | Accountant | Juniper Transit and Meridian Venue Works |
| dev@harbourfinch.test | Dev Malik | Harbour & Finch | Accountant | Sandbox only, so Juniper and Meridian links are refused |
| accounts@junipertransit.test | Juniper Accounts | Harbour & Finch | Client user | Juniper Transit only (upload and chat) |
| owner@lakesideledger.test | Ravi Iyer | Lakeside Ledger | Owner | Cedar Fulfilment only; a different firm |

Anyone can also sign up to create a new, empty practice.

## Try it (demo walkthrough)

1. Log in as the Harbour & Finch owner (`owner@harbourfinch.test`). Open **Juniper Transit**.
2. Ask: *Who supplied our steel stock, timber and safety shoes?* Click a citation number: the page opens on the right with the box highlighted.
3. Open **02_timber_handwritten_scan.pdf**: the totals check shows the printed total is 75.00 more than rows plus tax. Nothing is "fixed". The Warnings tab lists the unreadable scribble and a low-confidence cell.
4. Switch client to **Meridian Venue Works** (top bar). Ask: *Who supplied our steel, who manufactured it, and what GSTIN belongs to the manufacturer?* The seller, the manufacturer and the registrant's GSTIN come from different documents and are kept apart.
5. Open **Sandbox** and upload `fixtures/04_OCR_And_Recovery/corrupted_invoice_expected_failure.pdf` together with `01_text_invoice.pdf`: one fails at "reading" with the reason, the other becomes ready. With demo faults on, choose "simulate a temporary fault in indexing" to watch an automatic retry in the document's History tab.
6. Upload the same file twice: the second upload returns the existing document.
7. In a second browser window, log in as `dev@harbourfinch.test` (assigned only to Sandbox) and paste a Juniper URL: "Client workspace not found."
8. The Lakeside Ledger owner (`owner@lakesideledger.test`, another firm) sees only **Cedar Fulfilment**. Ask: *What is the claim deadline for a delayed temperature-controlled shipment?* The answer is 14 calendar days from Schedule C (page 13), shown against the 30-day standard rule it overrides.

## Run it locally

Needs Python 3.12, Node 20+, and Postgres 15+ with the `pgvector` extension.

```sh
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
cp .env.example .env          # set DATABASE_URL, GROQ_API_KEY, SEED_PASSWORD; COOKIE_SECURE=0 for http
(cd web && npm ci && npm run build)

set -a; . ./.env; set +a
.venv/bin/uvicorn app.main:app --port 8077   # web + API, creates the tables
.venv/bin/python -m app.worker               # in a second terminal
.venv/bin/python -m app.seed                 # demo firms, people and documents
```

Open http://localhost:8077. For front-end work, `cd web && npm run dev` serves on port 5190 and forwards `/api` to 8077.

Without `GROQ_API_KEY` everything works except written answers: questions return the ranked evidence instead.

## Deployment (Railway)

Three services from this repository: **Postgres** (Railway's PostgreSQL template, which includes pgvector), **web** (the Dockerfile as is, health check `/ping`, public domain) and **worker** (same image, start command `sh -c "python -m app.seed; exec python -m app.worker"`; the seed skips firms that already exist). Settings are the variables in `.env.example`, with `COOKIE_SECURE=1`; the worker needs only `DATABASE_URL` and `SEED_PASSWORD`. Measured peak memory: worker about 500 MB while reading a scan.

## Tests and evaluation

```sh
createdb desk_test   # pytest drops and recreates its schema
TEST_DATABASE_URL=postgresql://localhost/desk_test .venv/bin/python -m pytest
.venv/bin/python eval/run_eval.py --base-url http://localhost:8077
```

- `tests/` (38 tests, real Postgres, no network): every `/api/ws` route checked as anonymous, unassigned colleague, other firm and other client; IDs from another workspace; invites; duplicates including parallel uploads; every job transition, retries, lease takeover, late-worker writes refused, fair order across firms; extraction values on all demo files; answer verification; reuse and its invalidation.
- `eval/run_eval.py` signs up fresh firms on any deployment, uploads the demo files through the API and runs 16 end-to-end checks. Latest results: [eval/RESULTS.md](eval/RESULTS.md).

## Design in short

- **Two processes, one codebase:** `web` (FastAPI) and `worker`, sharing Postgres. The documents table is the job queue: leases with a claim token, two stages (extract, index), three attempts with back-off, at most two documents per firm at once, and the least recently served firm goes first.
- **Reading:** PyMuPDF text layer when the page has real text, otherwise RapidOCR in a child process. Rotated pages are turned upright; ink that cannot be read confidently is flagged, never guessed.
- **Extraction:** rules over the page layout (rows, table headers, labelled blocks). Money is decimal; missing values are `null`; mismatched totals are reported with the difference.
- **Search:** keyword search weighted by rarity, plus meaning search with a small CPU embedding model, merged; one passage per document first so no single long file crowds out the rest; party lines and cross-referenced sections are added.
- **Answers:** the model sees only numbered evidence from one workspace and must cite it; statements whose numbers or identifiers are not in the cited evidence are dropped. No surviving statement means "Not found".
- **Reuse:** keyed on the workspace's index version, the question, the document filter and recent turns; any new document invalidates it.

More in [HLD/](HLD/README.md) (system, capacity, scaling, failure handling) and [LLD/](LLD/README.md) (tables, API, job states, citation mapping, cache key).

## Limits

| | |
|---|---|
| File types | PDF, PNG, JPEG (checked by content, not by name) |
| File size | 15 MB; 20 files per upload |
| Per client workspace | 50 PDFs and 50 images |
| PDF pages | 60 |
| Image size | 40 megapixels |
| Written answers | 40 per firm per day, then evidence only |

## Known limitations and what I would fix next

- **Real handwriting.** The demo scans use a handwriting font, which OCR reads well. Real messy handwriting will produce more "unreadable" regions; the next step is a handwriting-capable OCR model or a vision model for flagged regions only.
- Extraction is rule-based. Invoices with unusual layouts (no clear header row, labels the rules do not know) come back with missing fields rather than wrong ones; an LLM fallback for missing fields is the next addition.
- Files are stored in Postgres; object storage is the first change for scale.
- The login throttle is in memory, so it is per web process.
- No password reset, e-mail sending, document deletion or billing.

## Tools and APIs used

| Tool | Used for | Notes |
|---|---|---|
| [Groq API](https://console.groq.com/) with `openai/gpt-oss-120b` (fallback `openai/gpt-oss-20b`) | writing answers from evidence | free tier; strict JSON output |
| [RapidOCR](https://github.com/RapidAI/RapidOCR) (PP-OCR models on ONNX Runtime) | OCR of scans and photos | runs on CPU |
| [PyMuPDF](https://pymupdf.readthedocs.io/) | PDF text layer and page rendering | AGPL; a commercial product would need its licence or a swap to pypdfium2 |
| [fastembed](https://github.com/qdrant/fastembed) with `minishlab/potion-base-8M` | embeddings for meaning search | 256 dimensions, CPU |
| PostgreSQL + [pgvector](https://github.com/pgvector/pgvector) | data, job queue, keyword and vector search | |
| FastAPI, psycopg 3, React, Vite | web API and interface | |
| OpenCV, NumPy | image handling around OCR | |
| Railway | hosting | |

The demo documents in `fixtures/` are the synthetic files supplied with the assignment.
