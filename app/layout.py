"""Groups the lines of one page into tables and text blocks, in reading order.

The same code handles text-layer PDFs and OCR output, because both arrive as lines with a box.
No document type is assumed: a table is any row of short header cells followed by aligned rows.
"""
import math
import re
import statistics as st

NUMBER = re.compile(r"^\(?[-+]?[₹$€£]?\s?[\d,]*\.?\d+\)?%?$")
SECTION = re.compile(r"^(\d{1,2})\.\s+\S")                 # "13. Schedule C: ..."
CLAUSE = re.compile(r"^\d{1,2}\.\d{1,2}\s+[A-Za-z][A-Za-z ,&/()-]{2,60}$")  # "13.2 Operative requirement"
PAGE_NO = re.compile(r"^page\s+\d+\s*(of\s*\d+)?$", re.I)


def starts_section(text: str) -> bool:
    """'13. Schedule C: ...' is a heading; a wrapped sentence that happens to start with '01. An ...' is not."""
    return bool(SECTION.match(text)) and len(text) < 70 and not text.rstrip().endswith((",", ";"))


def prepare(lines: list[dict]) -> list[dict]:
    """Adds x0, x1, cy measured on a deskewed page. Boxes for display stay as they were."""
    lines = [dict(l) for l in lines]
    wide = sorted(l["a"] for l in lines if width(l) > 150 and not l.get("u"))
    angle = st.median(wide) if wide else 0.0
    r = math.radians(-angle)
    for l in lines:
        p = [(x * math.cos(r) - y * math.sin(r), x * math.sin(r) + y * math.cos(r)) for x, y in l["q"]]
        l["x0"] = (p[0][0] + p[3][0]) / 2
        l["x1"] = (p[1][0] + p[2][0]) / 2
        l["cy"] = sum(y for _, y in p) / 4
        l["tilted"] = abs(l["a"] - angle) > 3 and width(l) > 4 * l["h"]
    return lines


def width(l: dict) -> float:
    return math.dist(l["q"][0], l["q"][1])


def text_height(lines: list[dict]) -> float:
    hs = [l["h"] for l in lines if l["t"]]
    return st.median(hs) if hs else 10.0


def rows_of(lines: list[dict], h: float) -> list[list[dict]]:
    rows = []
    for l in sorted(lines, key=lambda l: l["cy"]):
        if rows and abs(l["cy"] - st.mean(c["cy"] for c in rows[-1])) < 0.65 * h:
            rows[-1].append(l)
        else:
            rows.append([l])
    for r in rows:
        r.sort(key=lambda l: l["x0"])
    return rows


def is_header(row: list[dict]) -> bool:
    return (len(row) >= 3 and all(len(c["t"]) < 30 for c in row)
            and not any(NUMBER.match(c["t"]) or ":" in c["t"] for c in row))


def find_tables(lines: list[dict], h: float) -> list[dict]:
    rows = rows_of([l for l in lines if l["t"] and not l["tilted"]], h)
    tables, i = [], 0
    while i < len(rows):
        header = rows[i]
        if not is_header(header):
            i += 1
            continue

        def column(cell):
            mid = (cell["x0"] + cell["x1"]) / 2
            return min(range(len(header)), key=lambda k: min(
                abs(header[k]["x0"] - cell["x0"]), abs((header[k]["x0"] + header[k]["x1"]) / 2 - mid),
                abs(header[k]["x1"] - cell["x1"])))

        body, j, last, pitch = [], i + 1, st.mean(c["cy"] for c in header), None
        while j < len(rows):
            row = rows[j]
            gap = st.mean(c["cy"] for c in row) - last
            if pitch and gap > 1.5 * pitch:
                break
            cols = [column(c) for c in row]
            if len(row) < max(2, math.ceil(len(header) * 0.6)) or len(set(cols)) < len(cols):
                break
            body.append(dict(zip(cols, row)))
            pitch = gap if pitch is None else (pitch + gap) / 2
            last = st.mean(c["cy"] for c in row)
            j += 1
        if body:
            tables.append({"header": header, "rows": body})
            i = j
        else:
            i += 1
    return tables


def find_blocks(lines: list[dict], h: float) -> list[list[dict]]:
    """Lines that share a left edge and sit close together form one block (a paragraph or labelled box)."""
    blocks = []
    for l in sorted(lines, key=lambda l: (l["cy"], l["x0"])):
        for b in reversed(blocks):
            p = b[-1]
            limit = (2.7 if len(b) == 1 else 1.75) * h
            if (abs(p["x0"] - l["x0"]) < 0.8 * h and 0 < l["cy"] - p["cy"] < limit and p["tilted"] == l["tilted"]
                    and not p.get("u") and not l.get("u") and not starts_section(l["t"]) and not CLAUSE.match(l["t"])):
                b.append(l)
                break
        else:
            blocks.append([l])
    return blocks


def analyse(lines: list[dict]) -> dict:
    """Returns {"tables": [...], "blocks": [...]} with items in reading order."""
    lines = prepare(lines)
    h = text_height(lines)
    tables = find_tables(lines, h)
    in_table = {id(c) for t in tables for c in t["header"]} | {id(c) for t in tables for r in t["rows"] for c in r.values()}
    rest = [l for l in lines if id(l) not in in_table]
    blocks = find_blocks(rest, h)
    items = [{"kind": "table", "top": t["header"][0]["cy"], "x0": t["header"][0]["x0"], "table": t} for t in tables]
    items += [{"kind": "block", "top": b[0]["cy"], "x0": b[0]["x0"], "lines": b} for b in blocks]
    # Reading order: top to bottom; blocks that start on the same band read left to right.
    items.sort(key=lambda it: (int(it["top"] // (1.5 * h)), it["x0"]))
    return {"items": items, "text_height": h}
