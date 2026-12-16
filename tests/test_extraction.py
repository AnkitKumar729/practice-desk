"""Extraction on the demo files: values checked by hand against the printed documents."""
import json
import subprocess
import sys
from decimal import Decimal

import pytest

from app.extract import extract, money, parse_date
from conftest import FIXTURES

MIME = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg"}


def read(rel: str):
    path = FIXTURES / rel
    out = subprocess.run([sys.executable, "-m", "app.reader", str(path), MIME[path.suffix]], capture_output=True, text=True)
    pages = [json.loads(l) for l in out.stdout.splitlines()]
    pages = [dict(p, page_no=p["page"]) for p in pages if "page" in p]
    return extract("doc-1", pages)[0] if pages else None


INVOICES = [  # file, vendor, number, date, rows, printed total, reconciliation, difference
    ("01_Juniper_Transit/01_steel_tax_invoice.pdf", "Northforge Steelworks", "NST-441", "2026-12-02", 30, "112406.80", "ok", "0.00"),
    ("01_Juniper_Transit/02_timber_handwritten_scan.pdf", "Cedarline Timber Company", "CT-205", "2026-12-02", 24, "273877.48", "mismatch", "75.00"),
    ("01_Juniper_Transit/03_safety_footwear_invoice.pdf", "Dockstep Industrial Footwear", "DS-119", "2026-12-02", 14, "432575.02", "ok", "0.00"),
    ("02_Meridian_Venue_Works/01_steel_distributor_invoice.pdf", "Rivetlane Metals Distribution", "RM-071", "2026-12-02", 27, "102288.30", "ok", "0.00"),
    ("02_Meridian_Venue_Works/02_credit_note_with_original_reference.pdf", "Rivetlane Metals Distribution", "CN-RM-071", "2026-12-02", 12, "-2102.76", "ok", "0.00"),
    ("04_OCR_And_Recovery/01_text_invoice.pdf", "Northbay Supplies", "JT-2026-014", "2026-12-02", 3, "11890.00", "ok", "0.00"),
    ("04_OCR_And_Recovery/03_scanned_invoice.png", "Quartz Paper Co.", "QP-2026-031", "2026-12-04", 3, "3250.00", "mismatch", "10.00"),
]


@pytest.mark.parametrize("rel,vendor,number,day,rows,total,status,diff", INVOICES)
def test_invoice_fields_rows_and_totals(rel, vendor, number, day, rows, total, status, diff):
    x = read(rel)
    f = {k: v["value"] for k, v in x["fields"].items()}
    assert (f["vendor"], f["invoice_number"], f["invoice_date"], f["currency"], f["total"]) == (vendor, number, day, "INR", total)
    assert len(x["line_items"]) == rows
    assert x["reconciliation"]["status"] == status and x["reconciliation"]["difference"] == diff
    for item in x["line_items"]:
        assert item["missing"] == [] and Decimal(item["quantity"]) * Decimal(item["unit_price"]) == Decimal(item["amount"])
        src = item["source"]
        assert src["document_id"] == "doc-1" and src["page"] >= 1 and len(src["bbox"]) == 4 and all(0 <= v <= 1 for v in src["bbox"])


def test_single_page_scan_reports_missing_total_not_zero():
    x = read("04_OCR_And_Recovery/timber_invoice_handwritten_rotated.jpg")
    assert x["pages"][0]["rotation"] == 90
    assert x["fields"]["total"] == {"value": None, "status": "missing"}
    assert x["reconciliation"]["status"] == "total_missing"
    codes = {w["code"] for w in x["warnings"]}
    assert {"missing_pages", "missing_field"} <= codes
    assert len(x["line_items"]) == 16


def test_handwriting_is_kept_and_scribbles_are_flagged():
    png = read("04_OCR_And_Recovery/03_scanned_invoice.png")
    text = " ".join(b.get("text", "") for p in png["pages"] for b in p["blocks"])
    assert "Recheck freight" in text
    flagged = [w for w in png["warnings"] if w["code"] == "illegible_region"]
    assert len(flagged) == 1 and flagged[0]["source"]["page"] == 1
    log = read("03_Cedar_Fulfilment/03_mixed_packet_handwritten_receiving_log.pdf")
    rows = [t for t in log["tables"] if t["header"][:2] == ["Description", "Qty"]][0]["rows"]
    assert len(rows) == 14 and ["Dry ice boxes", "9", "review", "Do not invoice yet"] in rows
    assert any(w["code"] == "illegible_region" for w in log["warnings"])


def test_register_keeps_all_rows_and_negative_credits():
    x = read("02_Meridian_Venue_Works/04_GST_sectionwise_invoice_register.pdf")
    rows = [r for t in x["tables"] for r in t["rows"]]
    assert len(rows) == 173
    credits = [r for r in rows if r[1] == "CREDIT"]
    assert credits and all(r[-1].startswith("-") for r in credits)
    assert sum(p["role"] == "register_entry" for p in x["parties"]) == 173


def test_parties_keep_seller_manufacturer_and_registrant_apart():
    inv = read("02_Meridian_Venue_Works/01_steel_distributor_invoice.pdf")
    roles = {(p["role"], p["name"], p["gstin"]) for p in inv["parties"]}
    assert ("seller", "Rivetlane Metals Distribution", "05DEMOX0071R1ZX") in roles
    assert ("manufacturer", "Arcbeam Rolling Works", None) in roles
    reg = read("02_Meridian_Venue_Works/03_manufacturer_registration_scan.pdf")
    assert ("registrant", "Arcbeam Rolling Works", "05DEMOX0105A1ZX") in {(p["role"], p["name"], p["gstin"]) for p in reg["parties"]}
    buyer = next(p for p in inv["parties"] if p["role"] == "buyer")
    assert buyer["gstin"] == "DEMO-BUYER-RM-071" and buyer["gstin_format_valid"] is False


def test_agreement_clause_keeps_its_section_path():
    x = read("03_Cedar_Fulfilment/02_vendor_agreement_24_pages.pdf")
    assert x["doc_type"] == "agreement" and x["page_count"] == 24
    blocks = [b for b in x["pages"][12]["blocks"] if b.get("text", "").startswith("13.2 ")]
    assert blocks and "within 14 calendar days" in blocks[0]["text"] and "Section 01. An incident notice" in blocks[0]["text"]


def test_money_and_dates_are_parsed_without_guessing():
    assert money("INR 1,24,500.50") == Decimal("124500.50")
    assert money("(1,000.00)") == Decimal("-1000.00")
    assert money("-94.00") == Decimal("-94.00")
    assert money("n/a") is None
    assert parse_date("02 DEC 2026") == "2026-12-02"
    assert parse_date("01/10/2026") == "2026-10-01"
    assert parse_date("31/02/2026") is None
