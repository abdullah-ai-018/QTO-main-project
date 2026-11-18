"""Benchmark detection against estimators' marked-up takeoffs. Local only: no AI calls.

Each plan set lives in data/plansets/<slug>/ with plans.pdf (the drawings) and markups.pdf (the
estimator's takeoff, exported as flat images with a legend of quantities per wall type).

    docker compose run --rm -T backend python scripts/benchmark_plansets.py markups   # OCR legends (slow, resumable)
    docker compose run --rm -T backend python scripts/benchmark_plansets.py compare   # detect on plans, write report

`run --rm` uses a separate container, so a memory-hungry OCR run cannot take the API down.

Output: data/benchmark/<slug>/markups.json, plans.json and data/benchmark/report.md
"""

import json
import os
import re
import sys
import time

import fitz
import numpy as np

from app.services.detection.doors import detect_doors
from app.services.detection.rooms import detect_rooms
from app.services.detection.wall_detect import detect, page_words
from app.services.documents.ocr import ocr_image, title_block_info
from app.services.documents.pdf_processing import SHEET_NUMBER, detect_scale, guess_sheet_info, page_text

DATA = "/app/data/plansets"
OUT = "/app/data/benchmark"
DPI = 150
QTY = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*(LF|SF|EA|lf|sf|ea)\b")


def norm_sheet(s: str) -> str:
    return re.sub(r"\.0+$", "", re.sub(r"[\s_]", "", (s or "").upper()).rstrip("."))  # A-101.00 == A-101


# ------------------------------------------------------------------ estimator markups

LABEL = re.compile(r"wall\s*type|furring|partition|shaft\s*wall|chase|ceiling|\bclg\b|soffit|\bdoor", re.I)
NUMBER = re.compile(r"^\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d*))?\s*(LF|SF|EA|SC|FT|')?\s*\W?\w?\s*$", re.I)


def legend_rows(words: list[dict]) -> list[dict]:
    """Legend rows: a takeoff label (wall type, ceiling, door...) and the number on the same line to its right.

    Bluebeam legends put the quantity in its own column, often without a unit, so the unit comes
    from what the label is: walls LF, ceilings SF, doors EA.
    """
    nums = []
    for w in words:
        m = NUMBER.match(w["text"])
        if m:
            q = float(m.group(1).replace(",", "") + ("." + m.group(2) if m.group(2) else ""))
            nums.append((w, q))
    rows = []
    for w in words:
        if not LABEL.search(w["text"]):
            continue
        y = (w["box"][1] + w["box"][3]) / 2
        h = max(4.0, w["box"][3] - w["box"][1])
        cands = [(n["box"][0] - w["box"][2], q) for n, q in nums
                 if abs((n["box"][1] + n["box"][3]) / 2 - y) < 0.6 * h and n["box"][0] >= w["box"][2] - 4
                 and n["box"][0] - w["box"][2] < 40 * h]
        if not cands:
            continue
        _, qty = min(cands)
        kind = classify(w["text"])
        unit = {"walls": "LF", "ceilings": "SF", "doors": "EA"}.get(kind, "")
        rows.append({"label": w["text"][:120], "qty": qty, "unit": unit})
    return rows


def classify(label: str) -> str:
    L = label.upper()
    if "DOOR" in L:
        return "doors"
    if any(k in L for k in ("CEILING", "CLG", "SOFFIT", "ACT ", "GWB CEIL")):
        return "ceilings"
    if any(k in L for k in ("WALL", "FURRING", "PARTITION", "SHAFT", "CHASE")):
        return "walls"
    return "other"


def read_markups(slug: str) -> dict:
    """OCR every markup page; saved after each page so a crash resumes where it stopped."""
    path = f"{OUT}/{slug}/markups.json"
    os.makedirs(f"{OUT}/{slug}", exist_ok=True)
    res = json.load(open(path)) if os.path.exists(path) else {"slug": slug, "pages": [], "done": False}
    if res.get("done"):
        return res
    doc = fitz.open(f"{DATA}/{slug}/markups.pdf")
    pages = res["pages"]
    budget = int(os.environ.get("PAGES_PER_RUN", "0")) or doc.page_count
    for i, pg in enumerate(doc):
        if i < len(pages):
            continue
        if budget <= 0:
            return res  # stop here; the next run resumes (keeps PaddleOCR memory bounded)
        budget -= 1
        t = time.time()
        pix = pg.get_pixmap(dpi=160)
        img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()
        words = ocr_image(img)
        number, title, _ = title_block_info(words, pix.width, pix.height)
        rows = legend_rows(words)
        pages.append({"page": i + 1, "sheet": number, "title": title, "rows": rows, "ocr_lines": len(words),
                      "size": [pix.width, pix.height], "words": words})
        json.dump(res, open(path, "w"), indent=1)
        del img, pix, words
        print(f"  {slug} markups p{i + 1}: sheet {number!r} {title[:40]!r} rows {len(rows)} ({time.time() - t:.0f}s)", flush=True)
    res["done"] = True
    json.dump(res, open(path, "w"), indent=1)
    return res


# ------------------------------------------------------------------ our detection on the plans

def run_plans(slug: str, sheets: set[str]) -> dict:
    path = f"{OUT}/{slug}/plans.json"
    cache = json.load(open(path)) if os.path.exists(path) else {"slug": slug, "sheets": {}}
    doc = fitz.open(f"{DATA}/{slug}/plans.pdf")
    for i, pg in enumerate(doc):
        number, title = guess_sheet_info(pg)
        key = norm_sheet(number)
        if key not in sheets or key in cache["sheets"]:
            continue
        scale = detect_scale(page_text(pg))
        entry = {"page": i + 1, "sheet": number, "title": title, "scale": scale[0] if scale else None}
        if scale:
            ppf = DPI * scale[1]
            t = time.time()
            w = detect(pg, DPI, ppf, skip_light=True)
            size = (int(pg.rect.width * DPI / 72), int(pg.rect.height * DPI / 72))
            r = detect_rooms(w["walls"], size, ppf, None, page_words(pg, DPI / 72))
            d = detect_doors(pg, DPI, ppf)
            entry.update({"wall_lf": w["stats"]["total_lf"], "walls": len(w["walls"]),
                          "room_sf": r["stats"].get("total_sqft", 0), "rooms": r["stats"]["rooms"],
                          "doors": d["stats"]["doors"], "seconds": round(time.time() - t, 1)})
        cache["sheets"][key] = entry
        print(f"  {slug} plans p{i + 1} {number}: {entry}", flush=True)
        json.dump(cache, open(path, "w"), indent=1)
    return cache


def report(slugs: list[str]) -> str:
    lines = ["# Benchmark: our detection vs the estimator's markups", "",
             "Local run, no AI. Estimator quantities are OCR'd from the legend on each markup sheet;",
             "ours come from vector wall, room and door detection on the same sheet of the plan set.", ""]
    for slug in slugs:
        mk = read_markups(slug)
        lines += [f"## {slug}", "", "| Sheet | Estimator walls LF | Ours LF | Estimator doors | Ours doors | Estimator ceilings SF | Ours rooms SF | Scale |",
                  "|---|---|---|---|---|---|---|---|"]
        by_sheet: dict[str, dict] = {}
        for p in mk["pages"]:
            if p.get("words"):
                p["rows"] = legend_rows(p["words"])
            key = norm_sheet(p["sheet"])
            if not key:
                continue
            agg = by_sheet.setdefault(key, {"walls": 0.0, "doors": 0.0, "ceilings": 0.0, "rows": 0, "sheet": p["sheet"]})
            for r in p["rows"]:
                c = classify(r["label"])
                if c == "walls" and r["unit"] == "LF":
                    agg["walls"] += r["qty"]
                elif c == "doors" and r["unit"] == "EA":
                    agg["doors"] += r["qty"]
                elif c == "ceilings" and r["unit"] == "SF":
                    agg["ceilings"] += r["qty"]
                agg["rows"] += 1
        ours = run_plans(slug, set(by_sheet))["sheets"]
        for key, e in by_sheet.items():
            o = ours.get(key, {})
            fmt = lambda v: f"{v:,.0f}" if isinstance(v, (int, float)) and v else "-"  # noqa: E731
            lines.append(f"| {e['sheet']} | {fmt(e['walls'])} | {fmt(o.get('wall_lf'))} | {fmt(e['doors'])} | {fmt(o.get('doors'))} | "
                         f"{fmt(e['ceilings'])} | {fmt(o.get('room_sf'))} | {o.get('scale') or ('not in plans' if not o else 'none found')} |")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "compare"
    only = sys.argv[2:] or sorted(d for d in os.listdir(DATA) if os.path.exists(f"{DATA}/{d}/markups.pdf"))
    os.makedirs(OUT, exist_ok=True)
    if mode == "markups":
        for s in only:
            read_markups(s)
    else:
        text = report(only)
        open(f"{OUT}/report.md", "w").write(text)
        print(text)
