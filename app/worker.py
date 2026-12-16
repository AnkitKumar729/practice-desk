"""Background worker. Run with `python -m app.worker`.

The documents table is the queue. A worker claims one document with a lease, reads it in a child
process (stage "extract"), then makes it searchable in one transaction (stage "index").
A crashed worker's lease runs out and another worker resumes from the stage that was saved.
"""
import base64
import hashlib
import json
import logging
import os
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from . import db, retrieve
from .extract import extract, norm_name

log = logging.getLogger("worker")
LEASE_SECONDS = 120
PAGE_TIMEOUT = 90
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = [5, 30]
FIRM_CAP = int(os.getenv("FIRM_CAP", "2"))  # documents of one firm processed at the same time

# Fair order: the firm that was served longest ago goes first, so one busy firm cannot starve others.
CLAIM_SQL = """
update documents d set status = 'processing', attempts = attempts + 1, claim_token = %(token)s,
       lease_until = now() + make_interval(secs => %(lease)s), started_at = now()
where d.id = (
  select q.id from documents q
  where ((q.status = 'queued' and q.run_after <= now()) or (q.status = 'processing' and q.lease_until < now()))
    and q.attempts < %(max)s
    and (select count(*) from documents p where p.firm_id = q.firm_id and p.status = 'processing'
         and p.lease_until >= now()) < %(cap)s
  order by (select max(s.started_at) from documents s where s.firm_id = q.firm_id) asc nulls first, q.created_at
  limit 1)
returning d.*"""


class Permanent(Exception):
    """A problem with the file itself; retrying cannot help."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class LostClaim(Exception):
    """Another worker took this document over after our lease ran out."""


def claim() -> dict | None:
    with db.conn() as c, c.transaction():
        c.execute("select pg_advisory_xact_lock(4201)")  # one claimer at a time, so the firm cap holds
        return c.execute(CLAIM_SQL, {"token": uuid.uuid4(), "lease": LEASE_SECONDS,
                                     "max": MAX_ATTEMPTS, "cap": FIRM_CAP}).fetchone()


def sweep() -> None:
    """A document whose worker died on its last allowed attempt is failed instead of retried forever."""
    for d in db.all("""update documents set status = 'failed', error_code = 'worker_lost', claim_token = null,
                       error_message = 'Processing stopped unexpectedly on every attempt.', lease_until = null
                       where status = 'processing' and lease_until < now() and attempts >= %s returning *""", (MAX_ATTEMPTS,)):
        event(d, "failed", "worker_lost")


def event(d: dict, name: str, detail: str | None = None) -> None:
    db.run("""insert into document_events (document_id, firm_id, workspace_id, event, stage, attempt, detail)
              values (%s, %s, %s, %s, %s, %s, %s)""",
           (d["id"], d["firm_id"], d["workspace_id"], name, d["stage"], d["attempts"], detail))


def guarded(c, d: dict, sql: str, params: dict | None = None) -> None:
    """Runs an update on this document only while we still hold its claim."""
    if c.execute(sql + " where id = %(id)s and claim_token = %(token)s",
                 {**(params or {}), "id": d["id"], "token": d["claim_token"]}).rowcount == 0:
        raise LostClaim()


def renew(c, d: dict) -> None:
    guarded(c, d, "update documents set lease_until = now() + make_interval(secs => %(lease)s)", {"lease": LEASE_SECONDS})


def maybe_fault(d: dict, stage: str) -> None:
    if d["simulate_fault"] == stage:
        with db.conn() as c:
            guarded(c, d, "update documents set simulate_fault = null")
        raise RuntimeError(f"Simulated transient error during {stage} (demo).")


def read_pages(d: dict) -> None:
    """Runs the reader child and saves each page as it arrives. Pages saved earlier are skipped."""
    saved = {r["page_no"] for r in db.all("select page_no from pages where document_id = %s", (d["id"],))}
    data = db.one("select bytes from blobs where document_id = %s", (d["id"],))["bytes"]
    with tempfile.NamedTemporaryFile() as src, tempfile.TemporaryFile("w+") as errors:
        src.write(data)
        src.flush()
        cmd = [sys.executable, "-m", "app.reader", src.name, d["mime"], "--skip", ",".join(map(str, sorted(saved)))]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errors, text=True,
                                cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        lines: queue.Queue = queue.Queue()
        threading.Thread(target=lambda: [lines.put(l) for l in proc.stdout] + [lines.put(None)], daemon=True).start()
        try:
            while True:
                try:
                    line = lines.get(timeout=PAGE_TIMEOUT)
                except queue.Empty:
                    raise RuntimeError(f"Reading a page took longer than {PAGE_TIMEOUT} seconds.")
                if line is None:
                    break
                save_page(d, json.loads(line))
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        if proc.returncode == 3:
            errors.seek(0)
            last = [l for l in errors.read().splitlines() if l.startswith("{")][-1]
            problem = json.loads(last)
            raise Permanent(problem["error"], problem["message"])
        if proc.returncode != 0:
            raise RuntimeError(f"The reader stopped with exit code {proc.returncode}.")


def save_page(d: dict, item: dict) -> None:
    with db.conn() as c, c.transaction():
        renew(c, d)
        if "page_count" in item:
            c.execute("update documents set page_count = %s where id = %s", (item["page_count"], d["id"]))
            return
        c.execute("""insert into pages (document_id, page_no, firm_id, workspace_id, source, rotation, width, height,
                     mean_conf, lines, image) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                     on conflict (document_id, page_no) do nothing""",
                  (d["id"], item["page"], d["firm_id"], d["workspace_id"], item["source"], item["rotation"],
                   item["width"], item["height"], item["mean_conf"], json.dumps(item["lines"]),
                   base64.b64decode(item["image"])))


def load_pages(d: dict) -> list[dict]:
    return db.all("""select page_no, source, rotation, width, height, mean_conf, lines from pages
                     where document_id = %s order by page_no""", (d["id"],))


def run_extract(d: dict) -> None:
    maybe_fault(d, "extract")
    read_pages(d)
    pages = load_pages(d)
    if not pages or not any(l["t"] for p in pages for l in p["lines"]):
        raise Permanent("no_text_found", "No readable text was found in this file.")
    expected = db.one("select page_count from documents where id = %s", (d["id"],))["page_count"] or 0
    if len(pages) < expected:
        raise RuntimeError(f"Only {len(pages)} of {expected} pages were saved.")
    export, _, _ = extract(str(d["id"]), pages)
    with db.conn() as c:
        guarded(c, d, "update documents set extraction = %(x)s, doc_type = %(t)s, stage = 'index', attempts = 1",
                {"x": json.dumps(export), "t": export["doc_type"]})
    d.update(stage="index", attempts=1)
    event(d, "extracted", f"{len(pages)} page(s), {len(export['warnings'])} warning(s)")


def text_hash(chunk: dict) -> str:
    text = norm_name(chunk["text"])
    if chunk["kind"] != "row":
        text = re.sub(r"\d+", "#", text)  # clauses repeated in every section differ only by their number
    return hashlib.md5(text.encode()).hexdigest()


def run_index(d: dict) -> None:
    maybe_fault(d, "index")
    _, chunks, parties = extract(str(d["id"]), load_pages(d))
    vectors = retrieve.embed([c["search_text"] for c in chunks])
    with db.conn() as c, c.transaction():
        guarded(c, d, "update documents set lease_until = lease_until")
        c.execute("delete from chunks where document_id = %s", (d["id"],))
        c.execute("delete from parties where document_id = %s", (d["id"],))
        chunk_ids = {}
        for ch, vec in zip(chunks, vectors):
            row = c.execute("""insert into chunks (document_id, firm_id, workspace_id, page_no, kind, section, text, text_hash,
                               bbox, confidence, embedding, tsv) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                               to_tsvector('english', %s)) returning id""",
                            (d["id"], d["firm_id"], d["workspace_id"], ch["page_no"], ch["kind"], ch["section"], ch["text"],
                             text_hash(ch), ch["source"]["bbox"], ch["confidence"], vec, ch["search_text"])).fetchone()
            if ch["block"] is not None:
                chunk_ids[ch["block"]] = row["id"]
        for p in parties:
            c.execute("""insert into parties (document_id, firm_id, workspace_id, role, name, norm_name, gstin, page_no, bbox,
                         chunk_id, source_text) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                      (d["id"], d["firm_id"], d["workspace_id"], p["role"], p["name"], norm_name(p["name"]), p["gstin"],
                       p["source"]["page"], p["source"]["bbox"], chunk_ids.get(id(p["block"])) if p["block"] else None,
                       p["source"]["anchor"]))
        guarded(c, d, """update documents set status = 'ready', ready_at = now(), claim_token = null, lease_until = null,
                         error_code = null, error_message = null""")
        c.execute("update workspaces set index_version = index_version + 1 where id = %s", (d["workspace_id"],))
    event(d, "ready", f"{len(chunks)} searchable passages")


def process(d: dict) -> None:
    event(d, "started")
    try:
        if d["stage"] == "extract":
            run_extract(d)
        run_index(d)
    except LostClaim:
        log.warning("lost claim on %s", d["id"])
    except Permanent as e:
        fail(d, e.code, str(e))
    except Exception as e:  # anything else may be temporary: retry with a pause, at most MAX_ATTEMPTS times
        log.exception("attempt %s of %s failed", d["attempts"], d["id"])
        message = str(e) or type(e).__name__
        if d["attempts"] >= MAX_ATTEMPTS:
            fail(d, f"{d['stage']}_failed", f"Failed after {MAX_ATTEMPTS} attempts. Last error: {message}")
        else:
            wait = BACKOFF_SECONDS[min(d["attempts"], len(BACKOFF_SECONDS)) - 1]
            with db.conn() as c:
                try:
                    guarded(c, d, """update documents set status = 'queued', claim_token = null, lease_until = null,
                                     run_after = now() + make_interval(secs => %(wait)s), error_message = %(msg)s""",
                            {"wait": wait, "msg": f"Attempt {d['attempts']} failed: {message} Retrying in {wait} s."})
                except LostClaim:
                    return
            event(d, "retry_scheduled", f"{message} (waiting {wait} s)")


def fail(d: dict, code: str, message: str) -> None:
    with db.conn() as c:
        try:
            guarded(c, d, """update documents set status = 'failed', error_code = %(code)s, error_message = %(msg)s,
                             claim_token = null, lease_until = null""", {"code": code, "msg": message})
        except LostClaim:
            return
    event(d, "failed", f"{code}: {message}")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    db.init(size=2, app_name="practice-desk-worker")
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    log.info("worker started")
    while not stop.is_set():
        sweep()
        d = claim()
        if d:
            log.info("processing %s stage=%s attempt=%s", d["id"], d["stage"], d["attempts"])
            process(d)
        else:
            stop.wait(1.0)


if __name__ == "__main__":
    main()
