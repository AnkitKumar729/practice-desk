"""Uploads, status, extracted data and evidence files for one client workspace."""
import hashlib
import json
import os
from uuid import UUID

from fastapi import Depends, File, Form, HTTPException, Response, UploadFile

from . import db
from .access import Access, ws_router, workspace_access

MAX_BYTES = 15 * 1024 * 1024
MAX_FILES_PER_REQUEST = 20
MAX_PDFS = 50
MAX_IMAGES = 50
MAGIC = [(b"%PDF-", "application/pdf"), (b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg")]
LIMITS = {"max_file_mb": MAX_BYTES // (1024 * 1024), "max_files_per_upload": MAX_FILES_PER_REQUEST,
          "max_pdfs_per_workspace": MAX_PDFS, "max_images_per_workspace": MAX_IMAGES, "max_pdf_pages": 60,
          "max_image_megapixels": 40, "types": ["PDF", "PNG", "JPEG"]}


def sniff(data: bytes) -> str | None:
    """File type from the first bytes, not from the name."""
    return next((mime for magic, mime in MAGIC if data.startswith(magic)), None)


def demo_faults() -> bool:
    return os.getenv("DEMO_FAULTS") == "1"


def save_upload(a: Access, user_id, filename: str, data: bytes, fault: str | None = None) -> dict:
    name = os.path.basename(filename or "upload")[-200:] or "upload"
    if not data:
        return {"filename": name, "error": {"code": "empty_file", "message": "The file is empty."}}
    if len(data) > MAX_BYTES:
        return {"filename": name, "error": {"code": "too_large", "message": f"Files can be at most {LIMITS['max_file_mb']} MB."}}
    mime = sniff(data)
    if not mime:
        return {"filename": name, "error": {"code": "unsupported_type", "message": "Only PDF, PNG and JPEG files are accepted."}}
    sha = hashlib.sha256(data).digest()
    with db.conn() as c, c.transaction():
        c.execute("select 1 from workspaces where id = %s for update", (a.workspace_id,))  # one upload at a time per client
        same = c.execute("select id, status, filename from documents where workspace_id = %s and sha256 = %s",
                         (a.workspace_id, sha)).fetchone()
        if same:
            return {"filename": name, "document_id": str(same["id"]), "status": same["status"], "duplicate": True,
                    "message": f"Same file as \"{same['filename']}\", which is already in this workspace."}
        is_pdf = mime == "application/pdf"
        count = c.execute("""select count(*) as n from documents where workspace_id = %s and status <> 'failed'
                             and (mime = 'application/pdf') = %s""", (a.workspace_id, is_pdf)).fetchone()["n"]
        if count >= (MAX_PDFS if is_pdf else MAX_IMAGES):
            kind = "PDFs" if is_pdf else "images"
            return {"filename": name, "error": {"code": "limit_reached",
                                                "message": f"This workspace already has {count} {kind}, the limit."}}
        d = c.execute("""insert into documents (firm_id, workspace_id, filename, mime, size_bytes, sha256, uploaded_by, simulate_fault)
                         values (%s, %s, %s, %s, %s, %s, %s, %s) returning *""",
                      (a.firm_id, a.workspace_id, name, mime, len(data), sha, user_id,
                       fault if fault in ("extract", "index") and demo_faults() else None)).fetchone()
        c.execute("insert into blobs (document_id, bytes) values (%s, %s)", (d["id"], data))
        c.execute("""insert into document_events (document_id, firm_id, workspace_id, event, stage, attempt, detail)
                     values (%s, %s, %s, 'uploaded', 'extract', 0, %s)""",
                  (d["id"], a.firm_id, a.workspace_id, f"{mime}, {len(data)} bytes" + (" (fault planned: " + d["simulate_fault"] + ")" if d["simulate_fault"] else "")))
    return {"filename": name, "document_id": str(d["id"]), "status": "queued", "duplicate": False}


@ws_router.post("/documents", status_code=202)
def upload(files: list[UploadFile] = File(...), simulate_fault: str | None = Form(None),
           a: Access = Depends(workspace_access)):
    if len(files) > MAX_FILES_PER_REQUEST:
        raise HTTPException(400, f"Upload at most {MAX_FILES_PER_REQUEST} files at once.")
    results = [save_upload(a, a.user_id, f.filename, f.file.read(MAX_BYTES + 1), simulate_fault) for f in files]
    return {"documents": results}


@ws_router.get("/limits")
def limits():
    return {**LIMITS, "demo_faults": demo_faults()}


SUMMARY = """select id, filename, mime, size_bytes, status, stage, attempts, error_code, error_message, doc_type, page_count,
       created_at, ready_at, run_after,
       extraction->'fields'->'vendor'->>'value' as vendor, extraction->'fields'->'total'->>'value' as total,
       extraction->'fields'->'currency'->>'value' as currency,
       extraction->'reconciliation'->>'status' as reconciliation,
       coalesce(jsonb_array_length(extraction->'warnings'), 0) as warning_count
from documents"""


@ws_router.get("/documents")
def list_documents(a: Access = Depends(workspace_access)):
    docs = db.all(SUMMARY + " where workspace_id = %s and firm_id = %s order by created_at desc", (a.workspace_id, a.firm_id))
    version = db.one("select index_version from workspaces where id = %s", (a.workspace_id,))["index_version"]
    return {"documents": docs, "index_version": version}


def get_doc(a: Access, doc: UUID, columns: str = "*") -> dict:
    d = db.one(f"select {columns} from documents where id = %s and workspace_id = %s and firm_id = %s",
               (doc, a.workspace_id, a.firm_id))
    if not d:
        raise HTTPException(404, "Document not found in this client workspace.")
    return d


@ws_router.get("/documents/{doc}")
def document(doc: UUID, a: Access = Depends(workspace_access)):
    d = db.one(SUMMARY.replace("from documents", ", extraction from documents") +
               " where id = %s and workspace_id = %s and firm_id = %s", (doc, a.workspace_id, a.firm_id))
    if not d:
        raise HTTPException(404, "Document not found in this client workspace.")
    d["events"] = db.all("""select at, event, stage, attempt, detail from document_events where document_id = %s
                            and workspace_id = %s order by id""", (doc, a.workspace_id))
    d["pages"] = db.all("""select page_no, source, rotation, width, height, mean_conf from pages
                           where document_id = %s and workspace_id = %s order by page_no""", (doc, a.workspace_id))
    return d


@ws_router.post("/documents/{doc}/retry")
def retry(doc: UUID, a: Access = Depends(workspace_access)):
    d = db.one("""update documents set status = 'queued', attempts = 0, run_after = now(), error_code = null,
                  error_message = null where id = %s and workspace_id = %s and firm_id = %s and status = 'failed' returning *""",
               (doc, a.workspace_id, a.firm_id))
    if not d:
        raise HTTPException(409, "Only a failed document can be retried.")
    db.run("""insert into document_events (document_id, firm_id, workspace_id, event, stage, attempt, detail)
              values (%s, %s, %s, 'retry_requested', %s, 0, 'Retry pressed; resumes at the failed stage')""",
           (doc, a.firm_id, a.workspace_id, d["stage"]))
    return {"document_id": str(doc), "status": "queued", "stage": d["stage"]}


@ws_router.get("/documents/{doc}/pages/{page_no}/image")
def page_image(doc: UUID, page_no: int, a: Access = Depends(workspace_access)):
    row = db.one("select image from pages where document_id = %s and page_no = %s and workspace_id = %s and firm_id = %s",
                 (doc, page_no, a.workspace_id, a.firm_id))
    if not row:
        raise HTTPException(404, "Page not found.")
    return Response(bytes(row["image"]), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@ws_router.get("/documents/{doc}/original")
def original(doc: UUID, a: Access = Depends(workspace_access)):
    d = get_doc(a, doc, "id, filename, mime")
    data = db.one("select bytes from blobs where document_id = %s", (doc,))["bytes"]
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in d["filename"])
    return Response(bytes(data), media_type=d["mime"], headers={
        "Content-Disposition": f'attachment; filename="{safe}"', "X-Content-Type-Options": "nosniff"})


@ws_router.get("/documents/{doc}/export.json")
def export(doc: UUID, a: Access = Depends(workspace_access)):
    d = get_doc(a, doc, "id, filename, status, sha256, extraction")
    if not d["extraction"]:
        raise HTTPException(409, f"This document has no extraction yet (status: {d['status']}).")
    body = {**d["extraction"], "filename": d["filename"], "sha256": d["sha256"].hex(), "status": d["status"]}
    return Response(json.dumps(body, indent=2, default=str), media_type="application/json")


@ws_router.get("/chunks/{chunk_id}")
def chunk(chunk_id: int, a: Access = Depends(workspace_access)):
    """One cited passage with its parent section, for the evidence viewer."""
    c = db.one("""select c.id, c.document_id, c.page_no, c.kind, c.section, c.text, c.bbox, c.confidence, d.filename
                  from chunks c join documents d on d.id = c.document_id
                  where c.id = %s and c.workspace_id = %s and c.firm_id = %s""", (chunk_id, a.workspace_id, a.firm_id))
    if not c:
        raise HTTPException(404, "Passage not found in this client workspace.")
    if c["section"] and c["kind"] != "row":
        c["context"] = [r["text"] for r in db.all("""select text from chunks where document_id = %s and section = %s
                                                     and kind <> 'row' order by id""", (c["document_id"], c["section"]))]
    return c
