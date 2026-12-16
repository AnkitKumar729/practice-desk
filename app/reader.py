"""Turns one uploaded file into text lines per page.

Runs as a child process (`python -m app.reader FILE MIME [--skip 1,2]`) so a hang, crash or
out-of-memory on one file only fails that file, and OCR memory is returned when it exits.
Prints one JSON object per page on stdout; on a permanent problem prints {"error": code} on
stderr and exits with code 3.

Every line is {"t": text, "q": 4-point box in page pixels, "c": confidence, "a": angle, "h": height}.
Unread ink gets {"t": "", "u": 1}. Text-layer lines have confidence 1.0.
"""
import base64
import json
import math
import sys

import cv2
import numpy as np
import pymupdf

MAX_PAGES = 60
MAX_PIXELS = 40_000_000
OCR_DPI = 144
STORE_LONG_SIDE = 1400
MIN_TEXT_CHARS = 20

_engine = None


class Unreadable(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def engine():
    """RapidOCR with the settings measured on the demo scans (see README, 'OCR settings')."""
    global _engine
    if _engine is None:
        import logging
        logging.disable(logging.WARNING)
        from rapidocr import RapidOCR
        _engine = RapidOCR(params={
            "EngineConfig.onnxruntime.intra_op_num_threads": 1,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            "EngineConfig.onnxruntime.enable_cpu_mem_arena": False,
            # The angle classifier flipped some words upside down (9988 -> 8866 at confidence 1.0).
            "Global.use_cls": False,
            "Rec.rec_batch_num": 1,
            "Global.max_side_len": 2000,
            "Det.limit_type": "max",
            "Det.limit_side_len": 960,
        })
    return _engine


def ocr(img: np.ndarray) -> list[dict]:
    r = engine()(img)
    if r.txts is None:
        return []
    return [ocr_line(np.asarray(q, float).tolist(), t, float(c)) for q, t, c in zip(r.boxes, r.txts, r.scores) if t.strip()]


def ocr_line(q, text: str, conf: float) -> dict:
    angle = math.degrees(math.atan2(q[1][1] - q[0][1], q[1][0] - q[0][0]))
    return {"t": text.strip(), "q": [[round(x, 1), round(y, 1)] for x, y in q], "c": round(conf, 3),
            "a": round(angle, 2), "h": round(math.dist(q[0], q[3]), 1)}


def mean_conf(lines: list[dict]) -> float:
    return sum(l["c"] for l in lines) / len(lines) if lines else 0.0


def ocr_upright(img: np.ndarray) -> tuple[np.ndarray, list[dict], int]:
    """OCR, turning the image if the text reads sideways or upside down. Returns (image, lines, rotation)."""
    lines = ocr(img)
    words = [l for l in lines if len(l["t"]) >= 3]
    sideways = sum(1 for l in words if l["h"] > math.dist(l["q"][0], l["q"][1])) > len(words) / 2
    options = [(img, lines, 0)]
    if sideways:
        options = [(np.ascontiguousarray(np.rot90(img, k)), None, r) for k, r in ((-1, 90), (1, 270))]
    elif mean_conf(lines) < 0.8:
        options.append((np.ascontiguousarray(np.rot90(img, 2)), None, 180))
    scored = [(im, ls if ls is not None else ocr(im), r) for im, ls, r in options]
    return max(scored, key=lambda o: mean_conf(o[1]))


def unread_ink(img: np.ndarray, lines: list[dict]) -> list[tuple[int, int, int, int]]:
    """Areas with ink that no OCR box covers, e.g. scribbles or handwriting OCR skipped."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 15)
    for kernel in ((1, w // 12), (h // 25, 1)):  # remove table rules and long lines
        rules = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones(kernel, np.uint8))
        ink = cv2.subtract(ink, cv2.dilate(rules, np.ones((3, 3), np.uint8)))
    pad = np.array([[-6, -6], [6, -6], [6, 6], [-6, 6]])
    for l in lines:
        cv2.fillPoly(ink, [cv2.convexHull((np.array(l["q"]) + pad).astype(np.int32))], 0)
    grown = cv2.dilate(ink, np.ones((9, 9), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(grown)
    regions = []
    for x, y, bw, bh, _ in stats[1:]:
        pixels = int((ink[y:y + bh, x:x + bw] > 0).sum())
        if bw > 0.03 * w and bh > 0.012 * h and pixels > 150 and bw < 0.9 * w and pixels / (bw * bh) >= 0.09:
            regions.append((int(x), int(y), int(bw), int(bh)))
    return regions


def second_look(img: np.ndarray, lines: list[dict]) -> list[dict]:
    """Re-read each uncovered ink area at double size. Keep it only if it is clearly text, else flag it."""
    out = []
    for x, y, w, h in unread_ink(img, lines):
        crop = img[max(0, y - 12):y + h + 12, max(0, x - 12):x + w + 12]
        crop = cv2.copyMakeBorder(cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC),
                                  40, 40, 40, 40, cv2.BORDER_REPLICATE)
        found = ocr(crop)
        text = " ".join(l["t"] for l in found)
        conf = min((l["c"] for l in found), default=0.0)
        q = [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]
        # A scribble can come back as one confident letter, so the text must also fill the area.
        if conf >= 0.9 and len(text) >= w / h:
            out.append(ocr_line(q, text, conf))
        else:
            out.append({"t": "", "q": q, "c": 0.0, "a": 0.0, "h": float(h), "u": 1})
    return out


def jpeg(img: np.ndarray) -> str:
    h, w = img.shape[:2]
    scale = min(1.0, STORE_LONG_SIDE / max(h, w))
    if scale < 1:
        img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 78])
    return base64.b64encode(buf.tobytes()).decode()


def ocr_page(img: np.ndarray) -> dict:
    img, lines, rotation = ocr_upright(img)
    lines += second_look(img, lines)
    return {"source": "ocr", "rotation": rotation, "img": img, "lines": lines}


def pixmap_to_bgr(pix) -> np.ndarray:
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, pix.n)
    return np.ascontiguousarray(a[:, :, :3][:, :, ::-1])


def text_layer(page, scale: float) -> list[dict]:
    m = page.rotation_matrix * pymupdf.Matrix(scale, scale)
    turn = pymupdf.Matrix(page.rotation)
    out = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            text = "".join(s["text"] for s in line["spans"]).strip()
            if not text:
                continue
            r = pymupdf.Rect(line["bbox"]) * m
            d = pymupdf.Point(line["dir"]) * turn
            out.append({"t": text, "q": [[r.x0, r.y0], [r.x1, r.y0], [r.x1, r.y1], [r.x0, r.y1]], "c": 1.0,
                        "a": round(math.degrees(math.atan2(d.y, d.x)), 2), "h": round(line["spans"][0]["size"] * scale, 1)})
    return out


def good_text(lines: list[dict]) -> bool:
    text = "".join(l["t"] for l in lines)
    broken = sum(1 for ch in text if ch == "�" or "" <= ch <= "")
    return len(text) >= MIN_TEXT_CHARS and broken <= 0.05 * len(text)


def pdf_pages(path: str, skip: set[int]):
    try:
        doc = pymupdf.open(path, filetype="pdf")
    except Exception as e:
        raise Unreadable("unreadable_pdf", f"The PDF could not be opened ({type(e).__name__}).")
    if doc.needs_pass:
        raise Unreadable("encrypted_pdf", "The PDF is password-protected.")
    if doc.page_count == 0:
        raise Unreadable("unreadable_pdf", "The PDF has no pages.")
    if doc.page_count > MAX_PAGES:
        raise Unreadable("too_many_pages", f"The PDF has {doc.page_count} pages; the limit is {MAX_PAGES}.")
    yield {"page_count": doc.page_count}
    for no in range(1, doc.page_count + 1):
        if no in skip:
            continue
        try:
            page = doc[no - 1]
            pix = page.get_pixmap(dpi=OCR_DPI)
        except Exception as e:
            raise Unreadable("unreadable_pdf", f"Page {no} could not be read ({type(e).__name__}).")
        img = pixmap_to_bgr(pix)
        lines = text_layer(page, pix.width / page.rect.width)
        if good_text(lines):
            result = {"source": "text", "rotation": 0, "img": img, "lines": lines}
            area = page.rect.width * page.rect.height
            pictures = [pymupdf.Rect(i["bbox"]) * page.rotation_matrix for i in page.get_image_info()]
            pictures = [r for r in pictures if r.width * r.height > 0.15 * area]
            for r in pictures:  # a photo or scan pasted into a text page
                s = pix.width / page.rect.width
                x0, y0 = max(0, int(r.x0 * s)), max(0, int(r.y0 * s))
                found = ocr(np.ascontiguousarray(img[y0:int(r.y1 * s), x0:int(r.x1 * s)]))
                for l in found:
                    l["q"] = [[x + x0, y + y0] for x, y in l["q"]]
                result["lines"] += found
                result["source"] = "mixed"
        else:
            result = ocr_page(img)
        yield {"page": no, **result}


def image_pages(path: str):
    from PIL import Image
    try:
        with Image.open(path) as im:
            w, h = im.size
    except Exception as e:
        raise Unreadable("unreadable_image", f"The image could not be opened ({type(e).__name__}).")
    if w * h > MAX_PIXELS:
        raise Unreadable("image_too_large", f"The image is {w}x{h} pixels; the limit is {MAX_PIXELS // 1_000_000} megapixels.")
    img = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)  # applies camera rotation data
    if img is None:
        raise Unreadable("unreadable_image", "The image could not be decoded.")
    long_side = max(img.shape[:2])
    if long_side > 2400:
        s = 2400 / long_side
        img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    yield {"page_count": 1}
    yield {"page": 1, **ocr_page(img)}


def main(argv: list[str]) -> int:
    path, mime = argv[0], argv[1]
    skip = {int(x) for x in argv[3].split(",") if x} if len(argv) > 3 and argv[2] == "--skip" else set()
    try:
        pages = pdf_pages(path, skip) if mime == "application/pdf" else image_pages(path)
        for item in pages:
            if "img" in item:
                img = item.pop("img")
                h, w = img.shape[:2]
                lines = item["lines"]
                item.update(width=w, height=h, image=jpeg(img),
                            mean_conf=round(mean_conf([l for l in lines if not l.get("u")]), 3))
                if not any(l["t"] for l in lines):
                    item["empty"] = True
            print(json.dumps(item), flush=True)
    except Unreadable as e:
        print(json.dumps({"error": e.code, "message": str(e)}), file=sys.stderr, flush=True)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
