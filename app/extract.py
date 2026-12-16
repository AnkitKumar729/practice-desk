"""Turns the lines of a document into structured data, warnings and search chunks.

Nothing here knows the demo files. Fields are found by labels and table headers; every value
keeps a pointer to the line it came from. Missing stays null, and totals are checked, never fixed.
"""
import re
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation

from .layout import CLAUSE, PAGE_NO, analyse, rows_of, starts_section

GSTIN_FORMAT = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z]$")
GSTIN_ANY = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z]\b")
KV = re.compile(r"^([A-Za-z][A-Za-z ./()#&-]{1,40}?)\s*[:：]\s*(.+)$")
MONEY = re.compile(r"\(?[-+]?\s?[₹$€£]?\s?\d[\d,]*(?:\.\d+)?\)?")
AMOUNT_LINE = re.compile(r"^(?P<label>[A-Za-z][A-Za-z ()/%&.-]*?)\s*[:：]?\s*(?:INR|Rs\.?|₹|USD|US\$|\$|EUR|€|GBP|£)?\s*"
                         r"(?P<value>\(?-?\s?[\d,]*\d(?:\.\d+)?\)?)\s*$")
CURRENCIES = {"INR": "INR", "₹": "INR", "RS.": "INR", "RS": "INR", "USD": "USD", "US$": "USD", "$": "USD",
              "EUR": "EUR", "€": "EUR", "GBP": "GBP", "£": "GBP", "AED": "AED", "SGD": "SGD", "AUD": "AUD"}
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

ROLES = [("seller", r"supplier|seller|vendor|billed\s+from|sold\s+by"),
         ("buyer", r"bill(ed)?\s+to|buyer|customer|invoice\s+to"),
         ("consignee", r"ship(ped)?\s+to|consignee|deliver(y|ed)?\s+to"),
         ("registrant", r"registrant")]
COLUMNS = [("description", r"descr|particular|item|goods|product|service"),
           ("quantity", r"\bqty|quant|\bnos\b|hours"),
           ("unit_price", r"\brate\b|unit\s*price|price"),
           ("amount", r"amount|taxable|value|total"),
           ("hsn", r"hsn|sac"),
           ("sku", r"\bsku\b|\bcode\b"),
           ("tax_rate", r"^gst$|^tax$|tax\s*%|gst\s*%|tax\s*rate")]
DOC_TYPES = [("credit_note", r"credit\s+note"), ("gst_registration", r"registration\s+(record|certificate)"),
             ("register", r"\bregister\b"), ("agreement", r"agreement|contract"), ("notice", r"\bnotice\b"),
             ("invoice", r"invoice|\bbill\b|challan|receipt")]


def norm_name(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", s.lower()).split())


def money(text: str | None) -> Decimal | None:
    m = MONEY.search(text or "")
    if not m:
        return None
    raw = re.sub(r"[\s,₹$€£+]", "", m.group())
    negative = raw.startswith("(") or raw.startswith("-")
    try:
        value = Decimal(raw.strip("()-"))
    except InvalidOperation:
        return None
    return -value if negative else value


def quantity(text: str | None) -> tuple[Decimal | None, str | None]:
    m = re.match(r"^\s*(-?[\d,]*\.?\d+)\s*([A-Za-z]{1,6})?\s*$", text or "")
    if not m:
        return None, None
    return Decimal(m.group(1).replace(",", "")), (m.group(2) or None)


def parse_date(text: str) -> str | None:
    m = re.search(r"\b(\d{1,2})[\s/.-]+([A-Za-z]{3,9}|\d{1,2})[\s/.,-]+(\d{4})\b", text)
    if not m:
        m2 = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)
        return m2.group(0) if m2 else None
    d, mo, y = m.groups()
    month = MONTHS.get(mo[:3].lower()) if mo.isalpha() else int(mo)  # numeric dates read day first
    try:
        return date(int(y), month, int(d)).isoformat() if month else None
    except ValueError:
        return None


def s(v):
    return None if v is None else str(v)


class Doc:
    """Collects everything found while walking the pages of one document."""

    def __init__(self, doc_id: str, pages: list[dict]):
        self.doc_id, self.pages = doc_id, pages
        self.kv, self.amounts, self.blocks, self.tables, self.lines = [], [], [], [], []
        self.transcription = []

    def source(self, page: dict, lines: list[dict]) -> dict:
        w, h = page["width"], page["height"]
        xs = [x for l in lines for x, _ in l["q"]]
        ys = [y for l in lines for _, y in l["q"]]
        bbox = [round(max(0, min(xs)) / w, 4), round(max(0, min(ys)) / h, 4), round(min(w, max(xs)) / w, 4), round(min(h, max(ys)) / h, 4)]
        return {"document_id": self.doc_id, "page": page["page_no"], "bbox": bbox,
                "anchor": " ".join(l["t"] for l in lines if l["t"])[:200]}


def walk(doc: Doc) -> None:
    section, clause = "", ""
    for page in doc.pages:
        result = analyse(page["lines"])
        page_blocks = []
        free = []
        for it in result["items"]:
            if it["kind"] == "table":
                t = it["table"]
                header = [c["t"] for c in t["header"]]
                doc.tables.append({"page": page, "header": header, "header_lines": t["header"], "rows": t["rows"]})
                rows = [[r[k]["t"] if k in r else None for k in range(len(header))] for r in t["rows"]]
                all_lines = t["header"] + [c for r in t["rows"] for c in r.values()]
                page_blocks.append({"kind": "table", "header": header, "rows": rows, "source": doc.source(page, all_lines)})
                continue
            lines = it["lines"]
            free += lines
            text = " ".join(l["t"] for l in lines if l["t"])
            first = lines[0]
            if first.get("u"):
                kind = "unreadable"
            elif first["tilted"]:
                kind = "annotation"
            elif starts_section(text) and len(lines) == 1:
                kind, section, clause = "heading", text, ""
            elif CLAUSE.match(first["t"]):
                kind, clause = "paragraph", first["t"]
            elif len(lines) == 1 and len(text) < 60 and (text.isupper() or not re.search(r"[.:]", text)):
                kind = "heading"
            else:
                kind = "paragraph"
            path = " > ".join(p for p in (section, clause) if p)
            block = {"kind": kind, "text": text, "source": doc.source(page, lines), "page": page, "lines": lines, "section": path}
            doc.blocks.append(block)
            page_blocks.append({k: block[k] for k in ("kind", "text", "source")})
            for l in lines:
                m = KV.match(l["t"])
                if m:
                    doc.kv.append((m.group(1).strip(), m.group(2).strip(), page, l, block))
        for row in rows_of([l for l in free if l["t"] and not l["tilted"]], result["text_height"]):
            text = " ".join(l["t"] for l in row)
            m = AMOUNT_LINE.match(text)
            if m and money(m.group("value")) is not None:
                doc.amounts.append((m.group("label").strip(), money(m.group("value")), page, row))
        doc.lines += [(page, l) for l in page["lines"]]
        doc.transcription.append({"page": page["page_no"], "source": page["source"], "rotation": page["rotation"],
                                  "mean_confidence": page["mean_conf"], "blocks": page_blocks})


def doc_type(doc: Doc) -> str:
    for _, line in first_lines(doc):  # the title line decides; later lines only if it says nothing
        for name, pattern in DOC_TYPES:
            if re.search(pattern, line["t"], re.I):
                return name
    return "other"


def role_of(heading: str) -> str | None:
    """'SUPPLIER / BILLED FROM' -> seller. Titles such as 'Vendor Service Agreement' are not party boxes."""
    if len(heading) > 40 or ":" in heading or re.search(r"agreement|contract|notice|invoice|statement|register|record", heading, re.I):
        return None
    return next((r for r, p in ROLES if re.match(rf"^\W*({p})\b", heading, re.I)), None)


def field(doc: Doc, value, page=None, lines=None, method="rules") -> dict:
    if value is None:
        return {"value": None, "status": "missing"}
    conf = min(l["c"] for l in lines) if lines else None
    return {"value": value, "status": "ok", "method": method, "confidence": conf,
            "source": doc.source(page, lines) if page else None}


def find_kv(doc: Doc, include: str, exclude: str = r"$^"):
    for label, value, page, line, block in doc.kv:
        if re.search(include, label, re.I) and not re.search(exclude, label, re.I):
            return value, page, line, block
    return None


def parties(doc: Doc) -> list[dict]:
    found = []

    seen = set()

    def add(role, name, gstin, page, lines, block, alias_of=None):
        key = (role, norm_name(name), gstin)
        if key in seen and role != "register_entry":
            return  # continuation pages repeat the same party boxes
        seen.add(key)
        found.append({"role": role, "name": name, "gstin": gstin,
                      "gstin_format_valid": bool(gstin and GSTIN_FORMAT.match(gstin)) if gstin else None,
                      "alias_of": alias_of, "source": doc.source(page, lines), "block": block})

    for b in doc.blocks:
        role = role_of(b["lines"][0]["t"])
        if len(b["lines"]) < 2 or not role:
            continue
        kvs = {m.group(1).strip().lower(): (m.group(2).strip(), l) for l in b["lines"][1:] if (m := KV.match(l["t"]))}
        name_kv = next((kvs[k] for k in kvs if k in ("legal name", "name", "company", "business name")), None)
        name, name_line = name_kv if name_kv else (b["lines"][1]["t"], b["lines"][1])
        gst = next((v for k, v in kvs.items() if "gstin" in k), None)
        gstin = gst[0].split()[0] if gst else (GSTIN_ANY.search(b["text"]).group() if GSTIN_ANY.search(b["text"]) else None)
        add(role, name, gstin, b["page"], [name_line] + ([gst[1]] if gst else []), b)
        trade = kvs.get("trade name")
        if trade:
            add(role, trade[0], gstin, b["page"], [trade[1]], b, alias_of=name)
    for label, value, page, line, block in doc.kv:
        if re.search(r"^(manufacturer|manufactured by|made by)$", label, re.I):
            add("manufacturer", value, None, page, [line], block)
    for t in doc.tables:
        cols = {k: h for k, h in enumerate(t["header"])}
        g = next((k for k, h in cols.items() if re.search(r"gstin|gst\s*no", h, re.I)), None)
        n = next((k for k, h in cols.items() if re.search(r"counterparty|party|name|supplier|customer|recipient|vendor|buyer", h, re.I)), None)
        if g is None or n is None:
            continue
        for r in t["rows"]:
            if n in r:
                gstin = r[g]["t"] if g in r else None
                add("register_entry", r[n]["t"], gstin, t["page"], [r[n]] + ([r[g]] if g in r else []), None)
    return found


def line_items(doc: Doc, warnings: list) -> list[dict]:
    items = []
    for t in doc.tables:
        cols = {}
        for name, pattern in COLUMNS:
            k = next((k for k, h in enumerate(t["header"]) if k not in cols.values() and re.search(pattern, h, re.I)), None)
            if k is not None:
                cols[name] = k
        if not ({"description", "amount"} <= cols.keys() and cols.keys() & {"quantity", "unit_price"}):
            continue
        for r in t["rows"]:
            cell = lambda f: r.get(cols[f]) if f in cols else None
            text = lambda f: cell(f)["t"] if cell(f) else None
            qty, unit = quantity(text("quantity"))
            item = {"row": len(items) + 1, "sku": text("sku"), "description": text("description"), "hsn": text("hsn"),
                    "quantity": s(qty), "unit": unit, "unit_price": s(money(text("unit_price"))),
                    "amount": s(money(text("amount"))), "tax_rate": text("tax_rate")}
            item["missing"] = [f for f in ("description", "quantity", "unit_price", "amount") if item[f] is None]
            lines = list(r.values())
            item["confidence"] = min(l["c"] for l in lines)
            item["source"] = doc.source(t["page"], lines)
            if qty is not None and item["unit_price"] and item["amount"]:
                if abs(qty * Decimal(item["unit_price"]) - Decimal(item["amount"])) > Decimal("0.01"):
                    warnings.append({"code": "row_math_mismatch", "message": f"Row {item['row']}: quantity x unit price "
                                     f"= {qty * Decimal(item['unit_price'])}, but the amount shows {item['amount']}.",
                                     "source": item["source"]})
            items.append(item)
    return items


def pick_amount(doc: Doc, include: str, exclude: str):
    hits = [a for a in doc.amounts if re.search(include, a[0], re.I) and not re.search(exclude, a[0], re.I)]
    return hits[-1] if hits else None  # summaries sit at the end


def reconcile(doc: Doc, items: list[dict], warnings: list) -> tuple[dict, dict | None]:
    total = (pick_amount(doc, r"amount\s+due|balance\s+due|total\s+due|grand\s+total|invoice\s+total|printed\s+total|"
                              r"total\s+amount|amount\s+payable|net\s+payable", r"page|sub\s*-?\s*total")
             or pick_amount(doc, r"\btotal\b", r"page|sub\s*-?\s*total|taxable|before\s+tax|excl"))
    net = pick_amount(doc, r"net\s+taxable|taxable\s+value|sub\s*-?\s*total|net\s+amount|total\s+before\s+tax", r"page")
    used = {id(a) for a in (total, net) if a}
    charges = [a for a in doc.amounts if id(a) not in used and not re.search(r"page|total|net", a[0], re.I)
               and re.search(r"gst|tax|vat|cess|handling|freight|shipping|carriage|delivery|charge|round|discount", a[0], re.I)]
    amounts = [Decimal(i["amount"]) for i in items if i["amount"] is not None]
    rows_sum = sum(amounts, Decimal(0)) if items else None
    rec = {"rows_sum": s(rows_sum), "net_printed": s(net[1]) if net else None,
           "charges": [{"label": c[0], "amount": s(c[1])} for c in charges],
           "total_computed": None, "total_printed": s(total[1]) if total else None, "difference": None}
    if not items:
        rec["status"] = "no_line_items"
        return rec, total
    if len(amounts) < len(items):
        rec["status"] = "incomplete"
        warnings.append({"code": "rows_incomplete", "message": "Some rows have no amount, so totals cannot be checked fully."})
    if net and rows_sum != net[1]:
        warnings.append({"code": "net_mismatch", "message": f"Line items add up to {rows_sum}, but the printed net is {net[1]}.",
                         "source": doc.source(net[2], net[3])})
    computed = (net[1] if net else rows_sum) + sum((c[1] for c in charges), Decimal(0))
    rec["total_computed"] = s(computed)
    if total is None:
        rec["status"] = rec.get("status", "total_missing")
        return rec, None
    rec["difference"] = s(total[1] - computed)
    if abs(total[1] - computed) > Decimal("0.01"):
        rec["status"] = "mismatch"
        warnings.append({"code": "total_mismatch", "message": f"The printed total is {total[1]}, but the rows and listed "
                         f"charges give {computed} (difference {total[1] - computed}). Nothing was corrected.",
                         "source": doc.source(total[2], total[3])})
    else:
        rec.setdefault("status", "ok")
    return rec, total


def first_lines(doc: Doc, n: int = 3) -> list[tuple[dict, dict]]:
    page = doc.pages[0]
    return [(page, l) for l in sorted((l for l in page["lines"] if l["t"]), key=lambda l: l["q"][0][1])[:n]]


def invoice_fields(doc: Doc, kind: str, sellers: list[dict], total) -> dict:
    f = {}
    if sellers:
        p = sellers[0]
        f["vendor"] = {"value": p["name"], "status": "ok", "method": "rules", "confidence": None, "source": p["source"]}
    else:
        hit = find_kv(doc, r"^(supplier|seller|vendor|sold by|from)$")
        f["vendor"] = field(doc, hit[0], hit[1], [hit[2]]) if hit else field(doc, None)
    hit = find_kv(doc, r"(invoice|document|doc|bill|note)\s*(no|number|num|#)|^invoice$",
                  r"\bpo\b|original|delivery|ack|series|order|purchase|ref")
    if hit:
        f["invoice_number"] = field(doc, hit[0].split()[0], hit[1], [hit[2]])
    else:
        found = None
        for page, l in first_lines(doc):
            m = re.search(r"(?:invoice|bill|credit\s+note)\s*(?:no\.?|number|#)?\s*[:#]?\s*([A-Z0-9][A-Z0-9/-]*\d[A-Z0-9/-]*)", l["t"], re.I)
            if m:
                found = field(doc, m.group(1), page, [l])
                break
        f["invoice_number"] = found or field(doc, None)
    hit = find_kv(doc, r"^(invoice\s+|bill\s+|issue\s+)?date$|^dated$|date\s+of\s+(invoice|issue)")
    found = None
    if hit and parse_date(hit[0]):
        found = field(doc, parse_date(hit[0]), hit[1], [hit[2]])
    else:
        for page, l in first_lines(doc, 4):
            if parse_date(l["t"]):
                found = field(doc, parse_date(l["t"]), page, [l])
                break
    f["invoice_date"] = found or field(doc, None)
    hit = find_kv(doc, r"^currency$")
    code = None
    if hit:
        code = next((CURRENCIES[t] for t in re.findall(r"[A-Z$₹€£.]+", hit[0].upper()) if t in CURRENCIES), None)
    if code:
        f["currency"] = field(doc, code, hit[1], [hit[2]])
    else:
        seen = Counter()
        where = {}
        for page, l in first_lines(doc, 6) + [(t["page"], c) for t in doc.tables[:1] for c in t["header_lines"]]:
            for tok in re.findall(r"INR|USD|EUR|GBP|AED|SGD|AUD|US\$|₹|€|£", l["t"]):
                seen[CURRENCIES[tok]] += 1
                where.setdefault(CURRENCIES[tok], (page, l))
        if seen:
            code = seen.most_common(1)[0][0]
            page, line = where[code]
            f["currency"] = field(doc, code, page, [line])
        else:
            f["currency"] = field(doc, None)
    f["total"] = field(doc, s(total[1]), total[2], total[3]) if total else field(doc, None)
    if kind == "credit_note":
        hit = find_kv(doc, r"original\s+invoice|against\s+invoice|reference\s+invoice")
        f["original_invoice"] = field(doc, hit[0].split()[0], hit[1], [hit[2]]) if hit else field(doc, None)
    return f


def chunks(doc: Doc, title: str) -> list[dict]:
    """Search units: one per paragraph or labelled box, and one per table row."""
    repeated = Counter(re.sub(r"\d+", "#", norm_name(b["text"])) for b in doc.blocks)
    many_pages = len(doc.pages) >= 3
    out = []
    for b in doc.blocks:
        text = b["text"]
        if b["kind"] == "unreadable" or not text or PAGE_NO.match(text) or (starts_section(text) and len(b["lines"]) == 1):
            continue
        if many_pages and repeated[re.sub(r"\d+", "#", norm_name(text))] >= max(3, len(doc.pages) // 2) and len(text) < 200:
            continue  # running page headers and footers
        role = role_of(b["lines"][0]["t"])
        kind = "annotation" if b["kind"] == "annotation" else ("party" if role and len(b["lines"]) > 1 else "paragraph")
        out.append({"page_no": b["page"]["page_no"], "kind": kind, "section": b["section"], "text": text,
                    "search_text": f"{title} {b['section']} {text}", "source": b["source"],
                    "confidence": min(l["c"] for l in b["lines"]), "block": id(b)})
    for t in doc.tables:
        header = t["header"]
        for r in t["rows"]:
            text = "; ".join(f"{header[k]}: {c['t']}" for k, c in sorted(r.items()))
            out.append({"page_no": t["page"]["page_no"], "kind": "row", "section": " | ".join(header[:6]), "text": text,
                        "search_text": f"{title} {text}", "source": doc.source(t["page"], list(r.values())),
                        "confidence": min(c["c"] for c in r.values()), "block": None})
    return out


def extract(doc_id: str, pages: list[dict]) -> tuple[dict, list[dict], list[dict]]:
    """Returns (export JSON, search chunks, parties). `pages` come from the pages table, in order."""
    doc = Doc(doc_id, pages)
    walk(doc)
    kind = doc_type(doc)
    title = " ".join(l["t"] for _, l in first_lines(doc, 2))
    warnings = []
    found_parties = parties(doc)
    items = line_items(doc, warnings)
    rec, total = reconcile(doc, items, warnings)
    sellers = [p for p in found_parties if p["role"] == "seller" and not p["alias_of"]]
    fields = invoice_fields(doc, kind, sellers, total) if kind in ("invoice", "credit_note") or items else {}
    if fields:
        missing = [k for k in ("vendor", "invoice_number", "invoice_date", "currency", "total") if fields[k]["status"] == "missing"]
        if missing:
            warnings.append({"code": "missing_field", "message": "Not found in the document: " + ", ".join(missing) + "."})
    declared = [int(m.group(2)) for _, l in doc.lines if (m := re.search(r"page\s+(\d+)\s+of\s+(\d+)", l["t"], re.I))]
    if declared and max(declared) > len(pages):
        warnings.append({"code": "missing_pages", "message": f"The document says it has {max(declared)} pages, "
                         f"but {len(pages)} were uploaded. Totals on missing pages cannot be read."})
    for page, l in doc.lines:
        if l.get("u"):
            warnings.append({"code": "illegible_region", "message": "Handwriting or marks here could not be read reliably. "
                             "Review the original; nothing was guessed.", "source": doc.source(page, [l])})
        elif l["t"] and l["c"] < 0.9:
            warnings.append({"code": "low_confidence", "message": f"Read as \"{l['t']}\" with low confidence ({l['c']:.2f}).",
                             "source": doc.source(page, [l])})
    export = {
        "document_id": doc_id, "doc_type": kind, "title": title, "page_count": len(pages), "fields": fields,
        "parties": [{k: v for k, v in p.items() if k != "block"} for p in found_parties],
        "line_items": items,
        "tables": [{"page": t["page"]["page_no"], "header": t["header"],
                    "rows": [[r[k]["t"] if k in r else None for k in range(len(t["header"]))] for r in t["rows"]]} for t in doc.tables],
        "reconciliation": rec if items else None, "warnings": warnings, "pages": doc.transcription,
    }
    return export, chunks(doc, title), found_parties
