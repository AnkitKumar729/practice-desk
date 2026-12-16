"""Uploads, de-duplication, job states, retries and recovery."""
import os
import threading

import psycopg
import pytest

from app import db, worker
from conftest import fixture_bytes, wait_ready

TEXT_INVOICE = "04_OCR_And_Recovery/01_text_invoice.pdf"


def upload(client, ws, name, data, fault=None):
    r = client.post(f"/api/ws/{ws}/documents", files=[("files", (name, data))],
                    data={"simulate_fault": fault} if fault else None)
    assert r.status_code == 202, r.text
    return r.json()["documents"][0]


def clear_queue():
    """Tests share one database; park other tests' leftovers so claims are predictable."""
    db.run("update documents set status = 'failed', error_code = 'parked' where status in ('queued', 'processing')")


def events(doc):
    return [e["event"] for e in db.all("select event from document_events where document_id = %s order by id", (doc,))]


def test_upload_is_acknowledged_before_processing(world):
    d = upload(world.owner, world.juniper, "a.pdf", fixture_bytes(TEXT_INVOICE))
    assert d["status"] == "queued" and not d["duplicate"]
    docs = wait_ready(world.owner, world.juniper, [d["document_id"]])
    assert docs[d["document_id"]]["status"] == "ready"
    assert events(d["document_id"]) == ["uploaded", "started", "extracted", "ready"]


def test_same_bytes_are_one_document_and_same_name_is_not(world):
    data = fixture_bytes(TEXT_INVOICE)
    first = upload(world.owner, world.meridian, "x.pdf", data)
    again = upload(world.owner, world.meridian, "renamed.pdf", data)
    assert again["duplicate"] and again["document_id"] == first["document_id"]
    other = upload(world.owner, world.meridian, "x.pdf", data + b"\n% different bytes")
    assert not other["duplicate"] and other["document_id"] != first["document_id"]
    elsewhere = upload(world.other, world.other_ws, "x.pdf", data)  # other workspaces never share documents
    assert not elsewhere["duplicate"]


def test_parallel_duplicate_uploads_create_one_document(world):
    data = fixture_bytes(TEXT_INVOICE) + b"\n% parallel"
    results = []
    threads = [threading.Thread(target=lambda: results.append(upload(world.owner, world.juniper, "p.pdf", data))) for _ in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len({r["document_id"] for r in results}) == 1
    assert sum(not r["duplicate"] for r in results) == 1


def test_rejects_unsupported_and_empty_files(world):
    r = world.owner.post(f"/api/ws/{world.juniper}/documents",
                         files=[("files", ("notes.txt", b"hello")), ("files", ("empty.pdf", b"")),
                                ("files", ("ok.pdf", fixture_bytes(TEXT_INVOICE) + b"\n% ok"))]).json()["documents"]
    assert [x.get("error", {}).get("code") for x in r] == ["unsupported_type", "empty_file", None]


def test_broken_file_fails_without_retry_and_others_continue(world):
    bad = upload(world.owner, world.meridian, "bad.pdf", fixture_bytes("04_OCR_And_Recovery/corrupted_invoice_expected_failure.pdf"))
    good = upload(world.owner, world.meridian, "good.pdf", fixture_bytes(TEXT_INVOICE) + b"\n% good")
    docs = wait_ready(world.owner, world.meridian, [bad["document_id"], good["document_id"]])
    assert docs[bad["document_id"]]["status"] == "failed"
    assert docs[bad["document_id"]]["stage"] == "extract"
    assert docs[bad["document_id"]]["error_code"] == "unreadable_pdf"
    assert docs[bad["document_id"]]["attempts"] == 1
    assert docs[good["document_id"]]["status"] == "ready"


def test_transient_extract_error_is_retried(world):
    d = upload(world.owner, world.juniper, "t.pdf", fixture_bytes(TEXT_INVOICE) + b"\n% transient", fault="extract")
    docs = wait_ready(world.owner, world.juniper, [d["document_id"]])
    assert docs[d["document_id"]]["status"] == "ready"
    assert events(d["document_id"]) == ["uploaded", "started", "retry_scheduled", "started", "extracted", "ready"]


def test_index_retry_does_not_read_the_file_again(world, monkeypatch):
    clear_queue()
    d = upload(world.owner, world.juniper, "i.pdf", fixture_bytes(TEXT_INVOICE) + b"\n% index", fault="index")
    job = worker.claim()
    worker.process(job)  # extract succeeds, the planned index fault fires
    row = db.one("select status, stage, attempts from documents where id = %s", (d["document_id"],))
    assert (row["status"], row["stage"]) == ("queued", "index")
    monkeypatch.setattr(worker, "read_pages", lambda *_: pytest.fail("file was read again"))
    wait_ready(world.owner, world.juniper, [d["document_id"]])
    assert events(d["document_id"])[-3:] == ["retry_scheduled", "started", "ready"]


def test_retries_stop_after_three_attempts_and_manual_retry_resumes(world, monkeypatch):
    d = upload(world.owner, world.juniper, "r.pdf", fixture_bytes(TEXT_INVOICE) + b"\n% retries")

    def broken(*_):
        raise RuntimeError("OCR service timed out")
    monkeypatch.setattr(worker, "read_pages", broken)
    docs = wait_ready(world.owner, world.juniper, [d["document_id"]])
    doc = docs[d["document_id"]]
    assert (doc["status"], doc["stage"], doc["attempts"], doc["error_code"]) == ("failed", "extract", 3, "extract_failed")
    monkeypatch.undo()
    assert world.owner.post(f"/api/ws/{world.juniper}/documents/{d['document_id']}/retry").json()["status"] == "queued"
    assert wait_ready(world.owner, world.juniper, [d["document_id"]])[d["document_id"]]["status"] == "ready"


def test_expired_lease_is_resumed_and_late_worker_cannot_write(world):
    clear_queue()
    d = upload(world.owner, world.meridian, "l.pdf", fixture_bytes(TEXT_INVOICE) + b"\n% lease")
    first = worker.claim()
    assert str(first["id"]) == d["document_id"]
    db.run("update documents set lease_until = now() - interval '1 second' where id = %s", (first["id"],))
    second = worker.claim()  # another worker takes over
    assert second["id"] == first["id"] and second["attempts"] == 2
    with db.conn() as c, pytest.raises(worker.LostClaim):
        worker.renew(c, first)  # the old worker's writes are refused
    worker.process(second)
    assert db.one("select status from documents where id = %s", (first["id"],))["status"] == "ready"


def test_dead_worker_on_last_attempt_fails_instead_of_looping(world):
    d = upload(world.owner, world.meridian, "dead.pdf", fixture_bytes(TEXT_INVOICE) + b"\n% dead")
    clear_queue()
    db.run("""update documents set status = 'processing', attempts = 3, lease_until = now() - interval '1 second'
              where id = %s""", (d["document_id"],))
    assert worker.claim() is None
    worker.sweep()
    assert db.one("select status, error_code from documents where id = %s", (d["document_id"],)) == \
        {"status": "failed", "error_code": "worker_lost"}


def test_busy_firm_does_not_starve_another(world):
    clear_queue()
    for i in range(6):
        upload(world.owner, world.juniper, f"bulk{i}.pdf", fixture_bytes(TEXT_INVOICE) + f"\n% bulk {i}".encode())
    small = upload(world.other, world.other_ws, "one.pdf", fixture_bytes(TEXT_INVOICE) + b"\n% small")
    order = []
    for _ in range(3):
        job = worker.claim()
        order.append(str(job["firm_id"]))
        worker.process(job)
    assert world.other_firm in order[:2]
    clear_queue()


def test_firm_cap_limits_parallel_work(world):
    clear_queue()
    for i in range(4):
        upload(world.owner, world.meridian, f"cap{i}.pdf", fixture_bytes(TEXT_INVOICE) + f"\n% cap {i}".encode())
    claimed = [worker.claim() for _ in range(4)]
    assert sum(1 for c in claimed if c) == worker.FIRM_CAP
    clear_queue()
