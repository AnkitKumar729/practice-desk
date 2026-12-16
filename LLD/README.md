# Practice Desk: low-level design

## Modules

| File | Responsibility |
|---|---|
| `app/schema.sql` | all tables and indexes, applied at start-up |
| `app/db.py` | connection pool and three helpers (`one`, `all`, `run`) |
| `app/auth.py` | sign-up, login, sessions, invites, `/api/me` |
| `app/access.py` | `workspace_access` (the only workspace check) and `ws_router` |
| `app/firms.py` | client workspaces, members, assignments, invite links |
| `app/documents.py` | upload, list, detail, retry, page image, original file, export, chunk view |
| `app/worker.py` | claim loop, two stages, retries, leases |
| `app/reader.py` | child process: file → lines per page (text layer or OCR) |
| `app/layout.py` | lines → rows, tables and blocks in reading order |
| `app/extract.py` | tables and blocks → fields, parties, line items, totals check, warnings, chunks |
| `app/retrieve.py` | embeddings, search, evidence assembly |
| `app/answer.py` | prompt, LLM call, statement verification, answer reuse |
| `app/chat.py` | chats and questions |
| `app/main.py` | app, error format, same-site write check, `/ping`, `/ops`, static web app |

## Data model

```mermaid
erDiagram
    firms ||--o{ firm_members : has
    users ||--o{ firm_members : is
    firms ||--o{ workspaces : owns
    workspaces ||--o{ workspace_members : grants
    users ||--o{ workspace_members : is
    workspaces ||--o{ documents : holds
    documents ||--|| blobs : "original file"
    documents ||--o{ pages : "lines + image"
    documents ||--o{ document_events : history
    documents ||--o{ chunks : "search units"
    documents ||--o{ parties : "seller, buyer, ..."
    workspaces ||--o{ chats : has
    chats ||--o{ messages : has
    workspaces ||--o{ answer_cache : reuses
```

- `firm_members.role`: owner, admin, accountant. `workspace_members.role`: accountant (assignment) or client.
- `documents` is also the job: `status` (queued, processing, ready, failed), `stage` (extract, index), `attempts`, `run_after`, `claim_token`, `lease_until`, `error_code`, `error_message`. `unique (workspace_id, sha256)` de-duplicates.
- `pages.lines` holds every line with its box in page pixels, OCR confidence and an unreadable flag; `pages.image` is a JPEG (longest side 1400 px) used for citations.
- `chunks`: one per paragraph, party box, handwritten note or table row; `bbox` is 0–1 of the page; `tsv` for keyword search; `embedding vector(256)`.
- `workspaces.index_version` is bumped in the same transaction that makes a document ready.

## Access check

```python
def workspace_access(ws, user) -> Access:
    # owner/admin of the workspace's firm      -> role "admin"
    # accountant of that firm AND assigned     -> role "accountant"
    # client member of exactly this workspace  -> role "client"
    # anything else                            -> 404 "Client workspace not found."
```

`ws_router = APIRouter(prefix="/api/ws/{ws}", dependencies=[Depends(workspace_access)])`. Routes take the same dependency to get the IDs and filter every query on `workspace_id` and `firm_id`. Firm-level routes use `firm_role(firm, user, allowed)` (404 if not a member, 403 if the role is not allowed).

Writes need the header `X-Requested-With: practice-desk`; browsers cannot add it cross-site without a CORS approval this API never gives. The session cookie is `HttpOnly`, `Secure`, `SameSite=Lax`, stored as a SHA-256 hash.

## API contracts (main ones)

Errors are always `{"error": {"code", "message"}}`. The live contract is at `/docs`.

| Request | Response |
|---|---|
| `POST /api/ws/{ws}/documents` multipart `files[]`, optional `simulate_fault` | `202 {"documents": [{filename, document_id, status, duplicate, message?} or {filename, error:{code,message}}]}` |
| `GET /api/ws/{ws}/documents` | `{"documents": [{id, filename, status, stage, attempts, error_code, doc_type, vendor, total, reconciliation, warning_count, ...}], "index_version"}` |
| `GET /api/ws/{ws}/documents/{id}` | the row above plus `extraction`, `events[]`, `pages[]` |
| `POST /api/ws/{ws}/documents/{id}/retry` | `200 {status:"queued", stage}`; `409` unless failed |
| `GET /api/ws/{ws}/documents/{id}/export.json` | extraction JSON (below) |
| `POST /api/ws/{ws}/chats/{chat}/ask` `{question, document_id?}` | `{status, mode, answer, statements[{text, kind, evidence[]}], evidence[], dropped[], cache{hit, index_version, computed_at}, model, latency_ms, not_included}` |
| `GET /api/ws/{ws}/search?q=` | `{evidence[]}` without the LLM |

Export shape: `document_id, doc_type, title, page_count, fields{vendor, invoice_number, invoice_date, currency, total, original_invoice?}` where each field is `{value, status, method, confidence, source{document_id, page, bbox, anchor}}` (a missing field is `{value: null, status: "missing"}`, never 0), `parties[]`, `line_items[]` (strings for money, `missing[]` per row), `tables[]`, `reconciliation{status, rows_sum, net_printed, charges[], total_computed, total_printed, difference}`, `warnings[{code, message, source}]`, `pages[{page, source, rotation, mean_confidence, blocks[]}]`.

## Job states

```mermaid
stateDiagram-v2
    [*] --> queued: upload accepted
    queued --> processing: claim (lease 120 s)
    processing --> queued: temporary error, attempts < 3 (wait 5 s, then 30 s)
    processing --> queued: extract done, stage = index, attempts reset to 1
    processing --> ready: index done (same transaction bumps index_version)
    processing --> failed: file problem (no retry) or 3rd failed attempt
    processing --> processing: lease expired, another worker resumes
    failed --> queued: user presses Retry (same stage, attempts 0)
    ready --> [*]
```

- **Claim:** one SQL statement under `pg_advisory_xact_lock`: the queued (or lease-expired) document whose firm was served longest ago, skipping firms that already have `FIRM_CAP` documents processing.
- **Every write** after the claim is `... where id = %s and claim_token = %s`; zero rows updated means the lease was lost and the worker stops (`LostClaim`).
- **Permanent errors** (unreadable, encrypted, too many pages, image too large) fail at once. Everything else is treated as temporary.
- **Extract** saves pages and the extraction JSON, then moves to `index` with `attempts = 1`. **Index** reads saved pages, so an index retry never runs OCR again.
- **Duplicates:** the upload transaction locks the workspace row, then checks `sha256`; two simultaneous uploads of the same bytes give one document.
- **What survives a restart:** everything is in Postgres (original bytes, pages, extraction, chunks, job state and events, chats, cached answers). A restarted web process loses only the in-memory login throttle. A restarted worker loses nothing: queued documents wait, and a document it was processing is picked up again when its 120 s lease runs out, at the same stage and attempt count.

## Reading and extraction

One pipeline for every file; the reader decides per page, and everything after reading (layout, extraction, search, citations) is the same whatever the source.

| Input | How it is read |
|---|---|
| Clean text (the 24-page agreement, text invoices) | PyMuPDF text layer with word positions. No OCR, about 1.3 s for 24 pages. |
| Dense tables (the 173-row register, 30-row invoices) | Same reader; the layout step pairs every cell with its column header and keeps rows and totals in order, so a row is stored and cited as "Header: value; Header: value". |
| Difficult images (scans, photos, rotated pages, handwriting) | Rendered and read by RapidOCR, the only heavy step, in a child process with a 90 s per-page timeout. Rotation is detected; low-confidence text and unread ink are flagged, never guessed. A timeout or crash is a temporary error and is retried (see Job states). |

1. **Reader** (child process, so OCR memory is returned to the OS after each file): PyMuPDF text layer if a page has at least 20 characters and at most 5% broken characters; otherwise render at 144 dpi and run RapidOCR (detection limit 960 px, angle classifier off because it silently flipped digits). Pages whose boxes are mostly taller than wide are tried at 90° and 270°; low confidence pages at 180°. Ink not covered by any box is re-read at 2x; if it is still not confidently readable it becomes an `unreadable` line and an `illegible_region` warning.
2. **Layout:** deskew, cluster lines into rows by height, detect table headers (3+ short non-numeric cells), assign cells to columns, end tables at a large gap; other lines become blocks sharing a left edge.
3. **Extract:** document type from the title lines; parties from role headings (supplier / billed from, bill to, ship to, manufacturer, registrant); fields from labels; line items from tables that have description, amount and quantity or rate; money as `Decimal`. **Totals check:** row amounts vs printed net, then net plus listed charges vs the printed total. Mismatches are reported with the difference and nothing is changed.

## Search and citations

```mermaid
sequenceDiagram
    participant B as Browser
    participant W as Web
    participant P as Postgres
    participant L as Groq
    B->>W: POST /ask {question}
    W->>P: cache lookup (key includes index_version)
    alt reused
      P-->>W: stored answer
    else fresh
      W->>P: keyword (IDF) + vector search, top 8 per document each, merge (RRF k=60)
      W->>P: party lines, manufacturer → registrant follow, cross-referenced sections
      Note over W: connection released before the LLM call
      W->>L: evidence E1..En + question, strict JSON schema
      L-->>W: statements with evidence IDs
      Note over W: drop statements whose numbers/IDs are not in the cited evidence
      Note over W: add a referenced clause the model left out (quoted, both cited)
      W->>P: store answer (only real answers, never evidence-only)
    end
    W-->>B: statements + evidence (file, page, bbox, section)
```

- **Pick 8:** the best passage from each of the top 5 documents first (so a 24-page agreement cannot crowd out a 1-page notice), then fill by rank, at most 3 table rows per document; duplicates by `text_hash`.
- **Not found** is decided by the model reading the evidence, then confirmed by verification: if no fact statement survives, the answer is "Not found in the indexed documents." There is no similarity threshold.
- **Overrides are never hidden:** if a cited clause names another section ("overrides the standard deadline in Section 01") and that section's clause is in the evidence but no statement cites it, the server adds a `reference` statement that quotes both sentences and cites both passages. It is built from the documents, not written by the model.
- **Citation mapping:** statement → evidence ID → chunk → document, page, `bbox` (0–1) → page JPEG with the box drawn → link `/ws/{ws}/d/{doc}?page=N&chunk=ID`.

## Cache key

`sha256(firm, workspace, document filter, lower-cased question with spaces collapsed, last two turns, index_version, retrieval version, prompt version, model list)`. Lifetime 24 hours, at most 200 entries per workspace. Evidence-only results are never stored.

## Retry and duplicate rules (summary)

| Case | Rule |
|---|---|
| Same bytes, same workspace | existing document returned, `duplicate: true` |
| Same bytes, other workspace | separate document (workspaces never share) |
| Same name, different bytes | new document |
| Temporary error | back-off 5 s, 30 s; failed after 3 attempts |
| File problem | failed at once with the reason |
| Retry button | failed documents only; resumes at the failed stage |
