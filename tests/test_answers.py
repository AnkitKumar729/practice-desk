"""Answer checking, honest 'not found', and reuse that never serves stale evidence."""
from app import answer, db
from conftest import fixture_bytes, wait_ready

ITEMS = [{"id": "E1", "text": "The parties agree that ... within 14 calendar days after the scheduled delivery date.",
          "section": "13. Schedule C > 13.2 Operative requirement", "filename": "agreement.pdf", "page": 13},
         {"id": "E2", "text": "Seller (supplier / billed from): Cedarline Timber Company; GSTIN printed with it: 05DEMOX0205T1ZX",
          "section": "", "filename": "timber.pdf", "page": 1}]


def test_statements_with_unsupported_numbers_or_citations_are_dropped():
    kept, dropped = answer.verify([
        {"text": "A remedy request must be received within 14 calendar days (clause 13.2).", "evidence": ["E1"], "kind": "fact"},
        {"text": "The timber supplier's GSTIN is 05DEMOX0205T1ZX.", "evidence": ["E2"], "kind": "fact"},
        {"text": "The deadline is 30 days.", "evidence": ["E1"], "kind": "fact"},
        {"text": "The GSTIN is 05DEMOX0205T1ZX.", "evidence": ["E9"], "kind": "fact"},
        {"text": "The manufacturer's GSTIN is not printed in these documents.", "evidence": [], "kind": "missing"},
    ], ITEMS)
    assert [s["text"][:12] for s in kept] == ["A remedy req", "The timber s", "The manufact"]
    assert len(dropped) == 2


def fake_llm(statements, status="answered"):
    calls = []

    def call(messages):
        calls.append(messages)
        return {"status": status, "statements": statements}, "fake-model"
    return call, calls


def test_answer_is_reused_until_the_index_changes(world, monkeypatch):
    up = world.owner.post(f"/api/ws/{world.juniper}/documents",
                          files=[("files", ("inv.pdf", fixture_bytes("04_OCR_And_Recovery/01_text_invoice.pdf") + b"\n% cache"))]).json()
    wait_ready(world.owner, world.juniper, [up["documents"][0]["document_id"]])
    call, calls = fake_llm([{"text": "Northbay Supplies issued invoice JT-2026-014.", "evidence": ["E1"], "kind": "fact"}])
    monkeypatch.setattr(answer, "call_llm", call)
    monkeypatch.setenv("GROQ_API_KEY", "test")
    def ask(q, client=world.owner, **extra):  # a fresh chat each time: earlier turns are part of the cache key
        chat = client.post(f"/api/ws/{world.juniper}/chats").json()["id"]
        return client.post(f"/api/ws/{world.juniper}/chats/{chat}/ask", json={"question": q, **extra}).json()
    first = ask("Who issued invoice JT-2026-014?")
    assert first["cache"]["hit"] is False and first["status"] == "answered" and len(calls) == 1
    second = ask("who issued   invoice JT-2026-014?")
    assert second["cache"]["hit"] is True and len(calls) == 1
    other = ask("Who issued invoice JT-2026-014?", client=world.accountant)
    assert other["cache"]["hit"] is True  # same workspace, same evidence: reuse is safe
    new = world.owner.post(f"/api/ws/{world.juniper}/documents",
                           files=[("files", ("new.pdf", fixture_bytes("04_OCR_And_Recovery/01_text_invoice.pdf") + b"\n% newer"))]).json()
    wait_ready(world.owner, world.juniper, [new["documents"][0]["document_id"]])
    third = ask("Who issued invoice JT-2026-014?")
    assert third["cache"]["hit"] is False and third["cache"]["index_version"] > first["cache"]["index_version"]
    assert len(calls) == 2
    scoped = ask("Who issued invoice JT-2026-014?", document_id=new["documents"][0]["document_id"])
    assert scoped["cache"]["hit"] is False  # a different document filter is a different question
    chat = world.owner.post(f"/api/ws/{world.juniper}/chats").json()["id"]
    url = f"/api/ws/{world.juniper}/chats/{chat}/ask"
    world.owner.post(url, json={"question": "Who issued invoice JT-2026-014?"})
    follow_up = world.owner.post(url, json={"question": "Who issued invoice JT-2026-014?"}).json()
    assert follow_up["cache"]["hit"] is False  # same words after a different conversation can mean something else


def test_no_support_means_not_found(world, monkeypatch):
    call, _ = fake_llm([], status="not_found")
    monkeypatch.setattr(answer, "call_llm", call)
    monkeypatch.setenv("GROQ_API_KEY", "test")
    chat = world.owner.post(f"/api/ws/{world.juniper}/chats").json()["id"]
    r = world.owner.post(f"/api/ws/{world.juniper}/chats/{chat}/ask", json={"question": "What is the late payment interest rate?"}).json()
    assert r["answer"] == answer.NOT_FOUND


def test_model_outage_returns_evidence_not_a_false_not_found(world, monkeypatch):
    def down(messages):
        raise answer.LLMUnavailable("HTTP 503")
    monkeypatch.setattr(answer, "call_llm", down)
    monkeypatch.setenv("GROQ_API_KEY", "test")
    up = world.owner.post(f"/api/ws/{world.meridian}/documents",
                          files=[("files", ("inv.pdf", fixture_bytes("04_OCR_And_Recovery/01_text_invoice.pdf") + b"\n% outage"))]).json()
    wait_ready(world.owner, world.meridian, [up["documents"][0]["document_id"]])
    chat = world.owner.post(f"/api/ws/{world.meridian}/chats").json()["id"]
    r = world.owner.post(f"/api/ws/{world.meridian}/chats/{chat}/ask", json={"question": "Who supplied dock labels?"}).json()
    assert r["mode"] == "evidence_only" and r["evidence"] and r["answer"] != answer.NOT_FOUND
    assert db.one("select count(*) as n from answer_cache where value->>'mode' = 'evidence_only'")["n"] == 0
