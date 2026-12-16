"""End-to-end evaluation against a running deployment (local or live).

    python eval/run_eval.py --base-url https://your-app.example

It signs up two fresh firms, uploads the demo files through the API, waits for processing,
then checks extraction, search, answers, reuse, failure handling and isolation.
Results are written to eval/RESULTS.md. Uses about 11 language-model calls.
"""
import argparse
import secrets
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
HEADERS = {"X-Requested-With": "practice-desk"}
results = []


def check(name, given, expected, observed, passed, note=""):
    results.append({"name": name, "input": given, "expected": expected, "observed": observed,
                    "result": "pass" if passed is True else ("skipped" if passed is None else "FAIL"), "note": note})
    print(f"[{results[-1]['result']:>7}] {name}: {observed}")


class Session:
    def __init__(self, base):
        self.c = httpx.Client(base_url=base, headers=HEADERS, timeout=120, follow_redirects=True)

    def get(self, path, **kw):
        r = self.c.get(path, **kw)
        r.raise_for_status()
        return r.json()

    def post(self, path, **kw):
        r = self.c.post(path, **kw)
        r.raise_for_status()
        return r.json()


def signup(base, email, firm=None, invite=None) -> Session:
    s = Session(base)
    s.post("/api/signup", json={"name": email.split("@")[0], "email": email, "password": secrets.token_urlsafe(12),
                                "firm_name": firm, "invite": invite})
    return s


def upload(s, ws, paths, fault=None):
    files = [("files", (p.name, p.read_bytes())) for p in paths]
    return s.post(f"/api/ws/{ws}/documents", files=files, data={"simulate_fault": fault} if fault else None)["documents"]


def wait(s, ws, minutes=20):
    end = time.time() + minutes * 60
    while time.time() < end:
        docs = s.get(f"/api/ws/{ws}/documents")["documents"]
        if docs and all(d["status"] in ("ready", "failed") for d in docs):
            return {d["filename"]: d for d in docs}
        time.sleep(4)
    sys.exit("Timed out waiting for processing.")


def ask(s, ws, question):
    chat = s.post(f"/api/ws/{ws}/chats")["id"]  # a new chat per question, so earlier turns do not change it
    return s.post(f"/api/ws/{ws}/chats/{chat}/ask", json={"question": question})


def said(a):
    return " ".join(st["text"] for st in a.get("statements", []))


def cites(a, filename_part, text_part=None):
    """True if a kept statement cites evidence from that file (and, optionally, evidence containing text_part)."""
    ev = {e["id"]: e for e in a.get("evidence", [])}
    for st in a.get("statements", []):
        for eid in st["evidence"]:
            e = ev.get(eid)
            if e and filename_part in e["filename"] and (text_part is None or text_part in e["text"]):
                return True
    return False


def in_evidence(a, filename_part, text_part):
    return any(filename_part in e["filename"] and text_part in e["text"] for e in a.get("evidence", []))


def mode_note(a):
    return "" if a["mode"] == "answer" else "Answer writing unavailable; judged on retrieved evidence only."


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8077")
    base = ap.parse_args().base_url.rstrip("/")
    tag = secrets.token_hex(3)
    owner = signup(base, f"eval-owner-{tag}@example.test", f"Eval firm {tag}")
    firm = owner.get("/api/me")["firms"][0]["id"]
    spaces = {}
    for name, folder in [("Juniper", "01_Juniper_Transit"), ("Meridian", "02_Meridian_Venue_Works"),
                         ("Cedar", "03_Cedar_Fulfilment"), ("Sandbox", "04_OCR_And_Recovery")]:
        spaces[name] = owner.post(f"/api/firms/{firm}/workspaces", json={"name": name})["id"]
        if name != "Sandbox":
            upload(owner, spaces[name], sorted((FIXTURES / folder).iterdir()))
    ocr = FIXTURES / "04_OCR_And_Recovery"
    upload(owner, spaces["Sandbox"], [ocr / "03_scanned_invoice.png", ocr / "timber_invoice_handwritten_rotated.jpg"])
    sandbox_mixed = upload(owner, spaces["Sandbox"], [ocr / "corrupted_invoice_expected_failure.pdf", ocr / "01_text_invoice.pdf"])
    print("Uploaded; waiting for processing…")
    docs = {name: wait(owner, ws) for name, ws in spaces.items()}

    def export(space, filename):
        return owner.get(f"/api/ws/{spaces[space]}/documents/{docs[space][filename]['id']}/export.json")

    # 1-5: extraction
    x = export("Juniper", "01_steel_tax_invoice.pdf")
    rec = x["reconciliation"]
    check("1. Steel invoice", "01_steel_tax_invoice.pdf", "30 rows, total 112406.80, totals reconcile",
          f"{len(x['line_items'])} rows, total {x['fields']['total']['value']}, {rec['status']}",
          len(x["line_items"]) == 30 and x["fields"]["total"]["value"] == "112406.80" and rec["status"] == "ok")
    x = export("Juniper", "02_timber_handwritten_scan.pdf")
    seller = next((p for p in x["parties"] if p["role"] == "seller"), {})
    note = any("Recheck freight" in b.get("text", "") for p in x["pages"] for b in p["blocks"])
    check("2. Timber scan (OCR)", "02_timber_handwritten_scan.pdf",
          "24 rows, seller GSTIN 05DEMOX0205T1ZX, mismatch of 75.00, handwritten note kept",
          f"{len(x['line_items'])} rows, GSTIN {seller.get('gstin')}, {x['reconciliation']['status']} "
          f"{x['reconciliation']['difference']}, note {'kept' if note else 'missing'}",
          len(x["line_items"]) == 24 and seller.get("gstin") == "05DEMOX0205T1ZX"
          and x["reconciliation"]["difference"] == "75.00" and note)
    x = export("Sandbox", "03_scanned_invoice.png")
    flagged = [w for w in x["warnings"] if w["code"] == "illegible_region"]
    check("3. PNG invoice", "03_scanned_invoice.png", "total 3250.00, difference 10.00, scribble flagged not transcribed",
          f"total {x['fields']['total']['value']}, difference {x['reconciliation']['difference']}, {len(flagged)} flagged region(s)",
          x["fields"]["total"]["value"] == "3250.00" and x["reconciliation"]["difference"] == "10.00" and len(flagged) == 1)
    x = export("Meridian", "04_GST_sectionwise_invoice_register.pdf")
    rows = [r for t in x["tables"] for r in t["rows"]]
    credits = [r for r in rows if "CREDIT" in r]
    check("4. GST register", "04_GST_sectionwise_invoice_register.pdf", "173 rows, credit rows negative",
          f"{len(rows)} rows, {len(credits)} credit rows, all negative: {all(r[-1].startswith('-') for r in credits)}",
          len(rows) == 173 and credits and all(r[-1].startswith("-") for r in credits))
    x = export("Sandbox", "timber_invoice_handwritten_rotated.jpg")
    codes = {w["code"] for w in x["warnings"]}
    check("5. Single rotated page of a 2-page invoice", "timber_invoice_handwritten_rotated.jpg",
          "total missing (not 0), missing_pages warning",
          f"total {x['fields']['total']['value']!r}, rotation {x['pages'][0]['rotation']}, warnings {sorted(codes)}",
          x["fields"]["total"]["value"] is None and "missing_pages" in codes)

    # 6-10: answers
    a = ask(owner, spaces["Cedar"], "What is the claim deadline for a delayed temperature-controlled shipment? "
                                    "Does the service notice state a different deadline, or does the agreement supply it?")
    ok = in_evidence(a, "agreement", "14 calendar days") and in_evidence(a, "agreement", "30")
    if a["mode"] == "answer":
        # the 30-day rule it overrides must be shown, not hidden
        ok = ok and "14" in said(a) and "30" in said(a) and cites(a, "agreement", "14 calendar days")
    check("6. Cedar deadline across documents", "Cedar: claim deadline question",
          "14 calendar days (agreement p.13) overrides the 30-day standard; the notice states none",
          said(a)[:300] or a["answer"][:200], ok, mode_note(a))
    a = ask(owner, spaces["Juniper"], "Who supplied our steel stock, timber and safety shoes?")
    want = [("Northforge", "steel"), ("Cedarline", "timber"), ("Dockstep", "footwear")]
    ok = all(in_evidence(a, f, n) for n, f in want)
    if a["mode"] == "answer":
        ok = ok and all(n in said(a) and cites(a, f, n) for n, f in want)
    check("7. Three suppliers, each from its own bill", "Juniper: who supplied steel, timber, shoes",
          "Northforge (steel), Cedarline (timber), Dockstep (shoes), each cited to its own invoice",
          said(a)[:300] or a["answer"][:200], ok, mode_note(a))
    a = ask(owner, spaces["Meridian"], "Who supplied our steel, who manufactured it, and what GSTIN belongs to the manufacturer?")
    ok = in_evidence(a, "registration", "05DEMOX0105A1ZX") and in_evidence(a, "distributor", "Rivetlane")
    if a["mode"] == "answer":
        ok = ok and "Rivetlane" in said(a) and "Arcbeam" in said(a) and cites(a, "registration", "05DEMOX0105A1ZX")
    check("8. Seller vs manufacturer vs registrant", "Meridian: steel supplier, maker, maker's GSTIN",
          "Rivetlane sold, Arcbeam made, GSTIN 05DEMOX0105A1ZX from the registration (not the seller's)",
          said(a)[:300] or a["answer"][:200], ok, mode_note(a))
    a = ask(owner, spaces["Meridian"], "What GSTIN is listed for Orchard Span Hire?")
    gstins = {w for e in a["evidence"] if "Orchard" in e["text"] for w in e["text"].replace(";", " ").split() if w.startswith("05DEMOX")}
    ok = len(gstins) > 1
    if a["mode"] == "answer":
        ok = ok and (any(s["kind"] == "conflict" for s in a["statements"]) or sum(g in said(a) for g in gstins) > 1)
    check("9. Conflicting GSTINs", "Meridian: GSTIN of Orchard Span Hire",
          "reports a conflict: several GSTINs are printed for this name", said(a)[:300] or a["answer"][:200], ok,
          f"{len(gstins)} different GSTINs in evidence. " + mode_note(a))
    a1 = ask(owner, spaces["Cedar"], "What is the interest rate for late payment?")
    a2 = ask(owner, spaces["Juniper"], "What is the GSTIN of Lockstep Footwear Works?")
    llm = a1["mode"] == "answer" and a2["mode"] == "answer"
    invented = any("Lockstep" in st["text"] and "05DEMOX" in st["text"] for st in a2.get("statements", []))
    check("10. Honest 'not found'", "Cedar: late payment interest; Juniper: Lockstep's GSTIN",
          "Not found for both (no invented rate or GSTIN)", f"{a1['status']} / {a2['status']}: {said(a2)[:150]}",
          (a1["status"] == "not_found" and not invented) if llm else None,
          "Lockstep is named only as manufacturer; just the seller Dockstep has a GSTIN printed." if llm else mode_note(a1))

    # 11-14: processing and reuse
    steel = FIXTURES / "01_Juniper_Transit" / "01_steel_tax_invoice.pdf"
    again = upload(owner, spaces["Juniper"], [steel])[0]
    count = len(owner.get(f"/api/ws/{spaces['Juniper']}/documents")["documents"])
    check("11. Same file twice", "01_steel_tax_invoice.pdf uploaded again", "same document id, nothing new indexed",
          f"duplicate={again['duplicate']}, same id={again['document_id'] == docs['Juniper']['01_steel_tax_invoice.pdf']['id']}, {count} documents",
          again["duplicate"] and again["document_id"] == docs["Juniper"]["01_steel_tax_invoice.pdf"]["id"] and count == 3)
    bad, good = docs["Sandbox"]["corrupted_invoice_expected_failure.pdf"], docs["Sandbox"]["01_text_invoice.pdf"]
    check("12. Damaged PDF beside a good one", "corrupted_invoice_expected_failure.pdf + 01_text_invoice.pdf in one upload",
          "damaged one failed at extract without retries; the other ready",
          f"{bad['status']} at {bad['stage']} ({bad['error_code']}, attempts {bad['attempts']}); other {good['status']}",
          bad["status"] == "failed" and bad["stage"] == "extract" and bad["attempts"] == 1 and good["status"] == "ready")
    limits = owner.get(f"/api/ws/{spaces['Sandbox']}/limits")
    if limits["demo_faults"]:
        faulty = upload(owner, spaces["Sandbox"], [ocr / "timber_invoice_handwritten_page.png"], fault="index")[0]
        wait(owner, spaces["Sandbox"])
        d = owner.get(f"/api/ws/{spaces['Sandbox']}/documents/{faulty['document_id']}")
        events = [e["event"] for e in d["events"]]
        check("13. Temporary fault while indexing", "timber_invoice_handwritten_page.png with a simulated index fault",
              "ready on the second index attempt; OCR ran once", f"{d['status']}; events {events}",
              d["status"] == "ready" and events.count("extracted") == 1 and "retry_scheduled" in events)
    else:
        check("13. Temporary fault while indexing", "-", "ready on retry, OCR not repeated", "DEMO_FAULTS is off here", None,
              "Covered by tests/test_queue.py::test_index_retry_does_not_read_the_file_again")
    q = "Who issued invoice JT-2026-014 and what is its total?"
    r1, r2 = ask(owner, spaces["Sandbox"], q), ask(owner, spaces["Sandbox"], q)
    newer = upload(owner, spaces["Sandbox"], [ocr / "03_scanned_invoice.png"])  # duplicate: index must not change
    r3 = ask(owner, spaces["Sandbox"], q)
    upload(owner, spaces["Sandbox"], [FIXTURES / "01_Juniper_Transit" / "03_safety_footwear_invoice.pdf"])
    wait(owner, spaces["Sandbox"])
    r4 = ask(owner, spaces["Sandbox"], q)
    seq = ["reused" if r["cache"]["hit"] else "fresh" for r in (r1, r2, r3, r4)]
    expect = ["fresh", "reused", "reused", "fresh"] if r1["mode"] == "answer" else ["fresh"] * 4
    check("14. Answer reuse", "same question twice, after a duplicate upload, after a new document",
          " -> ".join(expect), " -> ".join(seq) + f" (index {r1['cache']['index_version']} -> {r4['cache']['index_version']})",
          seq == expect and newer[0]["duplicate"], mode_note(r1))

    # 15: isolation
    token = owner.post(f"/api/firms/{firm}/invites", json={"email": f"eval-colleague-{tag}@example.test", "role": "accountant"})["token"]
    colleague = signup(base, f"eval-colleague-{tag}@example.test", invite=token)
    outsider = signup(base, f"eval-outsider-{tag}@example.test", f"Eval firm {tag}")  # same firm name, different firm
    doc = docs["Juniper"]["01_steel_tax_invoice.pdf"]["id"]
    codes = [s.c.get(p).status_code for s in (colleague, outsider)
             for p in (f"/api/ws/{spaces['Juniper']}/documents", f"/api/ws/{spaces['Juniper']}/documents/{doc}/export.json",
                       f"/api/ws/{spaces['Juniper']}/search?q=steel")]
    check("15. Isolation", "Juniper URLs opened by an unassigned colleague and by another firm", "404 for every request",
          f"status codes {codes}", all(c == 404 for c in codes))

    # 16: one firm's processing does not block another firm's questions
    other_ws = outsider.post(f"/api/firms/{outsider.get('/api/me')['firms'][0]['id']}/workspaces", json={"name": "Busy"})["id"]
    busy = upload(outsider, other_ws, [FIXTURES / "01_Juniper_Transit" / "02_timber_handwritten_scan.pdf"])[0]
    a = ask(owner, spaces["Juniper"], "What GSTIN is listed for the timber supplier?")
    status = outsider.get(f"/api/ws/{other_ws}/documents/{busy['document_id']}")["status"]
    found = "05DEMOX0205T1ZX" in (said(a) if a["mode"] == "answer" else " ".join(e["text"] for e in a["evidence"]))
    check("16. Query during another firm's upload", "other firm uploads a 2-page scan; Juniper asks the timber GSTIN",
          "answer with 05DEMOX0205T1ZX while the other firm's file is still queued or processing",
          f"GSTIN found: {found}; other firm's file was {status} when the answer came back",
          found and status in ("queued", "processing"), mode_note(a))
    write(base)


def write(base):
    passed = sum(r["result"] == "pass" for r in results)
    lines = [f"# Evaluation results", "",
             f"Run {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC against `{base}` with `python eval/run_eval.py`. "
             f"**{passed} of {len(results)} passed**, {sum(r['result'] == 'FAIL' for r in results)} failed, "
             f"{sum(r['result'] == 'skipped' for r in results)} skipped.", "",
             "| Check | Input | Expected | Observed | Result | Note |", "|---|---|---|---|---|---|"]
    clean = lambda s: str(s).replace("|", "/").replace("\n", " ")
    lines += [f"| {clean(r['name'])} | {clean(r['input'])} | {clean(r['expected'])} | {clean(r['observed'])} | {r['result']} | {clean(r['note'])} |"
              for r in results]
    lines += ["", "## Notes", "",
              "- **Reuse (check 14).** A written answer is stored under a key made of the firm, the client workspace, the question, "
              "the document filter, the last two turns, the workspace's index version and the retrieval, prompt and model versions. "
              "A new ready document raises the index version in the same transaction that makes it searchable, so the next ask "
              "misses the old entry and is computed fresh. A duplicate upload changes nothing, so reuse is correct. Entries live "
              "24 hours, at most 200 per workspace; evidence-only answers are never stored.",
              "- **Limitation to address next.** Extraction is rule-based: an invoice whose layout the rules do not recognise comes "
              "back with missing fields (null), not wrong ones. The next step is a language-model fallback for missing fields only, "
              "checked against the page text the same way answers are.", ""]
    (ROOT / "eval" / "RESULTS.md").write_text("\n".join(lines) + "\n")
    print(f"\n{passed}/{len(results)} passed. Written to eval/RESULTS.md")


if __name__ == "__main__":
    main()
