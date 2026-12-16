# Practice Desk: high-level design

## What the system does

Accounting firms upload client documents (PDF, PNG, JPEG). Each file is read in the background (text layer or OCR), turned into structured data with page citations, indexed for search, and made available for questions. Answers cite the page and region they come from. Firms are tenants; each client of a firm has its own workspace, and nothing is shared across workspaces.

```mermaid
flowchart LR
    subgraph Browser
      UI[React app]
    end
    subgraph Web["web process (FastAPI)"]
      A[Access check<br/>workspace_access]
      U[Upload: type sniffing,<br/>limits, de-duplication]
      Q[Questions: search,<br/>answer, verify, reuse]
    end
    subgraph Worker["worker process (same code)"]
      C[Claim next document<br/>fair across firms]
      R[Reader child process<br/>PyMuPDF / RapidOCR]
      X[Extract: tables, fields,<br/>parties, totals check]
      I[Index: chunks + embeddings]
    end
    DB[(Postgres + pgvector<br/>documents = job queue,<br/>files, pages, chunks, cache)]
    LLM[Groq API<br/>gpt-oss-120b, 20b fallback]

    UI -->|cookie session| A --> U --> DB
    A --> Q --> DB
    Q -->|evidence only, no DB connection held| LLM
    C --> DB
    C --> R --> X --> I --> DB
```

Two processes run from one image: `web` answers HTTP, `worker` processes documents. They share only the database. The upload request stores the file and returns `202` straight away; the worker picks it up.

## Tenancy boundaries

```mermaid
flowchart TB
    F1[Firm: Harbour & Finch] --> W1[Workspace: Juniper Transit]
    F1 --> W2[Workspace: Meridian Venue Works]
    F2[Firm: Lakeside Ledger] --> W3[Workspace: Cedar Fulfilment]
    O1((owner/admin)) -.all workspaces of the firm.-> F1
    A1((accountant)) -.only assigned.-> W1
    C1((client user)) -.only own.-> W1
```

- Every client-scoped URL is `/api/ws/{ws}/...` and passes through one dependency, `workspace_access`, attached to the router itself. It returns the firm and workspace IDs, and every query filters on both.
- A workspace the user may not open returns the same 404 as one that does not exist, so IDs cannot be probed.
- Composite foreign keys `(workspace_id, firm_id)` stop a row from pointing at a workspace of another firm.
- Search, the answer cache and chats are keyed by workspace; a test walks every mounted `/api/ws` route and checks it as an anonymous user, an unassigned colleague, another firm and a client of another workspace.

## Assumptions and capacity

These are planning assumptions, not measurements.

| | Assumption | Result |
|---|---|---|
| Users | 5,000 accountants in 1,000 firms | |
| Peak-day uploads | 30 documents each | 150,000 documents |
| Pages | 2.5 per document | 375,000 pages |
| Scanned share | 40% need OCR | 150,000 OCR pages |
| OCR cost | about 8 s of one core per page (measured 3–10 s on a laptop; cloud CPUs are slower) | 333 core-hours: about 33 cores over 10 hours, 67 at a 2x peak |
| Questions | 40 per accountant per day | 200,000 a day, about 6 a second, 28 a second at a 5x peak |
| Storage | 0.5 MB per file | 75 GB of files a day |

Measured on the demo files (Apple laptop, one worker): the OCR child process peaks at about 400 MB; the 2-page timber scan takes about 10 s from start to ready, a 1-page scan about 3 s, the 24-page text agreement about 1.3 s; search plus evidence assembly over a 3-document workspace takes 2–17 ms. Expect a slower, shared CPU in the cloud.

## What scales separately

| Part | Grows with | How to scale |
|---|---|---|
| Web | requests | more web processes behind the load balancer; they are stateless apart from the login throttle (move it to Postgres or Redis then) |
| Worker | pages to OCR | more worker processes; scale on the age of the oldest queued document, not CPU |
| Database | chunks and files | files move to object storage first; then a read replica for search |
| LLM | questions | answer reuse, a per-firm daily cap, and evidence-only mode when the provider is down |

Growth order I would follow: files to object storage → more workers scaled on queue age → separate queues for text PDFs and OCR so quick files never wait behind scans → read replica for search → partition chunks by firm, adding a vector index only for very large workspaces → Postgres row-level security as a second lock → paid LLM tier with a circuit breaker.

## Fairness and shared limits

- **Queue fairness:** a claim takes the queued document of the firm that was served longest ago, and at most `FIRM_CAP` (2) documents of one firm are processed at the same time. A firm uploading 50 scans cannot block a firm uploading one invoice. Tested in `tests/test_queue.py`.
- **Upload limits:** 15 MB per file, 20 files per request, 50 PDFs and 50 images per workspace, 60 pages per PDF, 40 megapixels per image. Checked before anything is stored.
- **LLM budget:** at most 40 written answers per firm per day (configurable). Beyond that, and whenever the provider fails, the user gets the ranked evidence instead of a made-up answer or a false "not found".
- **Login throttle:** 10 attempts per email and address in 10 minutes.

## When something is slow or down

| Failure | What happens |
|---|---|
| OCR slow on one page | 90 s per-page timeout in the worker, then retry with back-off (5 s, 30 s), at most 3 attempts |
| Worker killed mid-job | its lease (120 s) expires; another worker resumes the document at the same stage; a worker that comes back late cannot write, because every write checks its claim token |
| Worker dies on the last attempt | a sweep marks the document failed (`worker_lost`) instead of looping |
| Broken or encrypted file | failed immediately at the extract stage with a clear reason, no retries; other files continue |
| Index stage fails | retried without reading the file again (pages are saved after extract) |
| LLM slow or down | 20 s timeout, then the fallback model, then evidence-only mode; never cached |
| Database down | requests fail with 5xx; no work is lost because the job state lives in the database |

## Signals and alerts

`GET /ops` (protected by a token) reports queue depth, age of the oldest queued document, failures per stage in the last hour, answer latency p50/p95, cache hit rate, evidence-only count, LLM calls in 24 h and connected workers.

| Alert | Threshold |
|---|---|
| Oldest queued document | over 5 minutes |
| Queue growing | for 15 minutes |
| Search p95 | over 300 ms |
| Answer p95 | over 8 s |
| Failure rate | over 5% of documents in an hour |
| LLM fallback / evidence-only rate | over 10% |
| Workers connected | 0 |

## Storage, indexing and cost trade-offs

- **Postgres as the queue.** The document row is the job; claims use a lease and an advisory lock. One system to run and back up, transactional with the data. At very high volume a dedicated queue would take load off the database.
- **Files in Postgres** (`blobs`). Simple and transactional for a demo; the first thing to move to object storage.
- **Search without a vector index.** Each query scans only one workspace's chunks (at most a few thousand), which is exact and fast. An approximate index (HNSW) would only pay off for very large workspaces and adds recall risk.
- **Small embedding model** (potion-base-8M, 256 dimensions, runs on CPU in milliseconds). Keyword search with rarity weighting carries identifiers such as GSTINs and invoice numbers; embeddings carry wording differences. The two rankings are merged.
- **OCR on CPU** (RapidOCR, ONNX). No GPU and no per-page fees; slower than a cloud OCR API. A paid OCR API is the switch to make if scan volume grows.
- **Answer reuse.** Keyed by firm, workspace, document filter, normalised question, recent turns, the workspace's index version and the prompt/retrieval/model versions. A new or re-indexed document bumps the index version, so a reused answer can never be based on an older set of documents.
