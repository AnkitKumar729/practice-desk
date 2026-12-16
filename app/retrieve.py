"""Search inside one client workspace and assemble cited evidence.

Two rankings are merged: keyword (rare words count more) and meaning (embeddings).
Only Ready documents of the given firm and workspace are ever read.
"""
import os
import re

import numpy as np

from . import db
from .extract import norm_name

EMBED_MODEL = "minishlab/potion-base-8M"
_model = None


def embed(texts: list[str]) -> list[np.ndarray]:
    global _model
    if _model is None:
        from fastembed import TextEmbedding
        _model = TextEmbedding(EMBED_MODEL, cache_dir=os.getenv("MODEL_CACHE"))
    return [np.asarray(v, dtype=np.float32) for v in _model.embed(texts)] if texts else []


SEARCH_SQL = """
with scope as (
  select c.* from chunks c join documents d on d.id = c.document_id
  where c.firm_id = %(firm)s and c.workspace_id = %(ws)s and d.status = 'ready'
    and (%(doc)s::uuid is null or c.document_id = %(doc)s::uuid)),
q as (select distinct lex from unnest(tsvector_to_array(to_tsvector('english', %(q)s))) lex),
n as (select count(*)::float n from scope),
idf as (select q.lex, ln(1 + (n.n - count(s.id) + 0.5) / (count(s.id) + 0.5)) w
        from q cross join n left join scope s on s.tsv @@ quote_literal(q.lex)::tsquery group by q.lex, n.n),
kw0 as (select s.id, s.document_id, sum(idf.w) score from scope s join idf on s.tsv @@ quote_literal(idf.lex)::tsquery
        group by s.id, s.document_id),
kw as (select id, row_number() over (order by score desc, id) r from
        (select *, row_number() over (partition by document_id order by score desc, id) per_doc from kw0) x where per_doc <= 8),
ve as (select id, row_number() over (order by dist, id) r from
        (select id, embedding <=> %(e)s dist, row_number() over (partition by document_id order by embedding <=> %(e)s, id) per_doc
         from scope) x where per_doc <= 8)
select s.id, s.document_id, s.page_no, s.kind, s.section, s.text, s.text_hash, s.bbox, s.confidence,
       coalesce(1.0 / (60 + kw.r), 0) + coalesce(1.0 / (60 + ve.r), 0) as score, kw.r as keyword_rank, ve.r as meaning_rank
from scope s left join kw using (id) left join ve using (id)
where kw.r is not null or ve.r is not null
order by score desc, s.id limit 150"""

# The title line ("TAX INVOICE ... NST-441 | 02 DEC 2026") tells the model which document a passage belongs to.
DOC_INFO = "select id, filename, doc_type, extraction->>'title' as title from documents where id = any(%s) and workspace_id = %s"


def search(c, firm, ws, question: str, document_id=None, k: int = 8, per_doc_first: int = 5) -> list[dict]:
    """Ranked, de-duplicated passages. The best passage of each of the top documents comes first."""
    vec = embed([question])[0]
    hits = c.execute(SEARCH_SQL, {"firm": firm, "ws": ws, "doc": document_id, "q": question, "e": vec}).fetchall()
    seen, picked, docs, per_doc = set(), [], [], {}
    for h in hits:  # pass 1: one passage from each of the best documents, so one big file cannot crowd out others
        if h["document_id"] not in docs and len(docs) < per_doc_first and h["text_hash"] not in seen:
            docs.append(h["document_id"])
            seen.add(h["text_hash"])
            per_doc[h["document_id"]] = 1
            picked.append(h)
    for h in hits:  # pass 2: fill by rank; at most 3 table rows per document
        if len(picked) >= k:
            break
        if h["text_hash"] in seen or (h["kind"] == "row" and per_doc.get(h["document_id"], 0) >= 3):
            continue
        seen.add(h["text_hash"])
        per_doc[h["document_id"]] = per_doc.get(h["document_id"], 0) + 1
        picked.append(h)
    picked.sort(key=lambda h: -h["score"])
    return picked


CROSS_REF = re.compile(r"\bsection\s+(\d{1,2})\b", re.I)
HAS_TERM = re.compile(r"\b\d+\s*(calendar|business|working)?\s*(day|month|hour|week|year)s?\b|\d+(\.\d+)?\s*%", re.I)


def cross_references(c, firm, ws, hits: list[dict]) -> list[dict]:
    """If a passage points to another section ("overrides ... Section 01"), bring that section's
    clauses that state a period or rate, so the override can be shown next to what it overrides."""
    extra = []
    for h in hits[:4]:
        for num in {int(m) for m in CROSS_REF.findall(h["text"])}:
            rows = c.execute("""select c.id, c.document_id, c.page_no, c.kind, c.section, c.text, c.text_hash, c.bbox,
                                c.confidence, 0.0 as score, null::int as keyword_rank, null::int as meaning_rank
                                from chunks c where c.document_id = %s and c.firm_id = %s and c.workspace_id = %s
                                and c.kind = 'paragraph' and c.section ~ %s order by c.id""",
                             (h["document_id"], firm, ws, rf"^0?{num}\.\s")).fetchall()
            for r in rows:
                body = re.sub(r"^\d{1,2}\.\d{1,2}\s+\S+(\s+\S+)?\s+", "", r["text"])
                if HAS_TERM.search(body) and r["id"] != h["id"]:
                    extra.append({**r, "via": f"Referenced by {h['section'] or 'a cited passage'}"})
    return extra[:2]


def related_parties(c, firm, ws, question: str, hits: list[dict]) -> list[dict]:
    """Party lines (seller, manufacturer, registrant ...) of the documents found, any party named in the
    question, and the registration of a named manufacturer. Exact name matches only; nothing is inferred."""
    asks_buyer = re.search(r"\b(buyer|bill(ed)?\s+to|consignee|ship(ped)?\s+to|customer)\b", question, re.I)
    roles = ["seller", "manufacturer", "registrant"] + (["buyer", "consignee"] if asks_buyer else [])
    doc_ids = list({h["document_id"] for h in hits})
    q = f" {norm_name(question)} "
    rows = c.execute("""select p.*, d.filename from parties p join documents d on d.id = p.document_id and d.status = 'ready'
                        where p.firm_id = %(firm)s and p.workspace_id = %(ws)s and (
                          (p.document_id = any(%(docs)s) and p.role = any(%(roles)s))
                          or (length(p.norm_name) > 3 and position(' ' || p.norm_name || ' ' in %(q)s) > 0))
                        order by p.document_id, p.page_no, p.id""",
                     {"firm": firm, "ws": ws, "docs": doc_ids, "roles": roles, "q": q}).fetchall()
    makers = {r["norm_name"] for r in rows if r["role"] == "manufacturer"}
    if makers:
        rows += c.execute("""select p.*, d.filename from parties p join documents d on d.id = p.document_id and d.status = 'ready'
                             where p.firm_id = %s and p.workspace_id = %s and p.norm_name = any(%s) and p.gstin is not null""",
                          (firm, ws, list(makers))).fetchall()
    out, seen = [], set()
    for r in rows:
        key = (r["role"], r["norm_name"], r["gstin"], r["document_id"] if r["role"] != "register_entry" else None)
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out[:14]


def parent_section(c, chunk: dict) -> str | None:
    if not chunk["section"] or chunk["kind"] == "row":
        return None
    rows = c.execute("""select text from chunks where document_id = %s and section = %s and kind <> 'row'
                        order by id""", (chunk["document_id"], chunk["section"])).fetchall()
    text = "\n\n".join(r["text"] for r in rows)
    return text[:3000] if len(rows) > 1 else None


def evidence(c, firm, ws, question: str, document_id=None) -> list[dict]:
    """Evidence items E1..En: ranked passages, cross-referenced clauses, then party lines."""
    hits = search(c, firm, ws, question, document_id)
    hits += [x for x in cross_references(c, firm, ws, hits) if x["id"] not in {h["id"] for h in hits}]
    parties = related_parties(c, firm, ws, question, hits)
    docs = {d["id"]: d for d in c.execute(DOC_INFO, (list({h["document_id"] for h in hits} | {p["document_id"] for p in parties}), ws)).fetchall()}
    items = []
    for i, h in enumerate(hits):
        items.append({"kind": h["kind"], "chunk_id": h["id"], "document_id": str(h["document_id"]),
                      "filename": docs[h["document_id"]]["filename"], "title": docs[h["document_id"]]["title"],
                      "page": h["page_no"], "section": h["section"],
                      "text": h["text"], "bbox": h["bbox"], "score": round(float(h["score"]), 5),
                      "keyword_rank": h["keyword_rank"], "meaning_rank": h["meaning_rank"], "via": h.get("via"),
                      "context": parent_section(c, h) if i < 3 else None})
    used = {it["chunk_id"] for it in items}
    for p in parties:
        if p["chunk_id"] in used and p["role"] not in ("manufacturer", "registrant"):
            continue  # the party box is already cited as a passage
        label = {"seller": "Seller (supplier / billed from)", "buyer": "Bill-to party", "consignee": "Consignee (ship to)",
                 "manufacturer": "Manufacturer named on this document", "registrant": "GST registrant (registration record)",
                 "register_entry": "Register row"}[p["role"]]
        text = f"{label}: {p['name']}" + (f"; GSTIN printed with it: {p['gstin']}" if p["gstin"] else "; no GSTIN printed next to this name on this document")
        items.append({"kind": "party", "role": p["role"], "chunk_id": p["chunk_id"], "document_id": str(p["document_id"]),
                      "filename": p["filename"], "title": docs[p["document_id"]]["title"], "page": p["page_no"],
                      "section": "", "text": text, "bbox": p["bbox"],
                      "anchor": p["source_text"], "score": None, "keyword_rank": None, "meaning_rank": None, "via": None,
                      "context": None})
    for n, it in enumerate(items, 1):
        it["id"] = f"E{n}"
    return items
