"""Proof PDF: walls found automatically, drawn on top of the real floor plan sheets.

    docker compose run --rm -T backend python scripts/proof_annotate.py

For each plan set in SHEETS: copies the floor plan pages, draws every detected wall as a red
centreline (pen width ~ wall thickness), stamps the totals on the sheet, and puts a summary page
first. Where the estimator's marked-up takeoff exists, the summary also shows how many of the
estimator's walls we found (recall) and how much of our length is in their scope (precision).
Output: data/benchmark/proof/<slug>-walls.pdf and data/benchmark/proof/summary.json
"""

import json
import os
import sys

import fitz

sys.path.insert(0, os.path.dirname(__file__))
import markup_overlay  # noqa: E402

from app.services.detection.wall_detect import detect  # noqa: E402
from app.services.documents.pdf_processing import detect_scale, guess_sheet_info, page_text  # noqa: E402

DPI = markup_overlay.DPI
OUT = "/app/data/benchmark/proof"
# Which pages are floor plans, and a display name, per plan set. Client data: kept in the
# git-ignored data folder, e.g. {"p1-some-job": {"name": "Some job, City", "floor_plan_pages": [14, 15]}}
SETS = json.load(open("/app/data/benchmark/sets.json"))
SHEETS = {k: v["floor_plan_pages"] for k, v in SETS.items()}
NAMES = {k: v["name"] for k, v in SETS.items()}
RED = (0.86, 0.12, 0.12)


def walls_for(slug, page, sheet):
    """Same detection as the app; scored against the estimator when their markup exists."""
    scale = detect_scale(page_text(page))
    if not scale:
        return None, None, {}
    score = {}
    try:
        r = markup_overlay.main(slug, sheet) if sheet else {"error": "no sheet number"}
        if "error" not in r:
            score = {k: r[k] for k in ("precision", "recall")}
            walls = json.load(open(f"/app/data/benchmark/{slug}/{sheet}_walls.json"))
            return walls, scale, score
    except FileNotFoundError:
        pass
    res = detect(page, DPI, DPI * scale[1], skip_light=True, max_thk_in=12)
    return res["walls"], scale, score


def stamp(page, text, fontsize=14):
    """Label in the top-left of the sheet as seen on screen, upright whatever the page rotation."""
    vis = fitz.Rect(30, 30, 520, 92) * page.derotation_matrix
    page.draw_rect(vis, color=RED, fill=(1, 1, 1), width=1.5, fill_opacity=0.92)
    page.insert_textbox(vis + (8, 6, -8, -4), text, fontsize=fontsize, color=RED, rotate=page.rotation,
                        fontname="helv")


def build(slug):
    src = fitz.open(f"/app/data/plansets/{slug}/plans.pdf")
    out = fitz.open()
    rows = []
    for pno in SHEETS[slug]:
        page = src[pno - 1]
        sheet, title = guess_sheet_info(page)
        walls, scale, score = walls_for(slug, page, sheet)
        out.insert_pdf(src, from_page=pno - 1, to_page=pno - 1)
        dst = out[-1]
        if not walls:
            rows.append({"sheet": sheet, "title": title, "error": "no scale or no walls"})
            continue
        k = 72 / DPI  # image px -> visible points
        lf = 0.0
        for w in walls:
            (x1, y1), (x2, y2) = w["points"]
            a = fitz.Point(x1 * k, y1 * k) * dst.derotation_matrix
            b = fitz.Point(x2 * k, y2 * k) * dst.derotation_matrix
            pen = max(1.2, w["thickness_in"] / 12 * DPI * scale[1] * k * 0.9)
            dst.draw_line(a, b, color=RED, width=pen, stroke_opacity=0.55, lineCap=1)
            lf += w["length_ft"]
        rows.append({"sheet": sheet, "title": title, "scale": scale[0], "walls": len(walls), "lf": round(lf), **score})
        stamp(dst, f"Walls found automatically: {len(walls)} runs, {lf:,.0f} LF\n"
                   f"Red = detected wall centreline. Scale {scale[0]}")
        print(f"  {slug} {sheet}: {len(walls)} walls, {lf:,.0f} LF {score}", flush=True)

    # Summary page first
    sp = out.new_page(0, width=1191, height=842)
    y = 60
    sp.insert_text((50, y), "Automatic wall detection: proof sheet", fontsize=24, fontname="hebo")
    y += 30
    sp.insert_text((50, y), NAMES[slug], fontsize=14, fontname="helv", color=(0.3, 0.3, 0.3))
    y += 24
    sp.insert_text((50, y), "Every red line on the following sheets was found by the software from the PDF itself, with no "
                   "manual input. Lengths are wall centrelines at the sheet's printed scale.", fontsize=10, fontname="helv")
    y += 36
    cols = [(50, "Sheet"), (150, "Title"), (520, "Scale"), (640, "Walls"), (720, "Length (LF)"),
            (840, "Estimator's walls found"), (1010, "Our length in estimator scope")]
    for x, h in cols:
        sp.insert_text((x, y), h, fontsize=10, fontname="hebo")
    y += 8
    sp.draw_line((50, y), (1140, y), width=0.8)
    for r in rows:
        y += 20
        vals = [r["sheet"], (r.get("title") or "")[:52], r.get("scale", "-"), str(r.get("walls", "-")),
                f"{r['lf']:,}" if "lf" in r else "-",
                f"{r['recall']:.0%}" if "recall" in r else "no markup to compare",
                f"{r['precision']:.0%}" if "precision" in r else "-"]
        for (x, _), v in zip(cols, vals):
            sp.insert_text((x, y), v, fontsize=10, fontname="helv")
    y += 34
    for line in ("Estimator's walls found (recall): share of the walls in the estimator's own marked-up takeoff that the "
                 "software also found.",
                 "Our length in estimator scope (precision): on interior fit-outs the estimator counts only new walls, "
                 "while the software marks every wall drawn,",
                 "including existing ones, so this figure is low there. Walls are reviewed and confirmed in the app "
                 "before quantities are used."):
        sp.insert_text((50, y), line, fontsize=9, fontname="helv", color=(0.3, 0.3, 0.3))
        y += 14
    os.makedirs(OUT, exist_ok=True)
    path = f"{OUT}/{slug}-walls.pdf"
    out.save(path, garbage=3, deflate=True)
    return rows, path


if __name__ == "__main__":
    summary = {}
    for slug in (sys.argv[1:] or SHEETS):
        rows, path = build(slug)
        summary[slug] = rows
        print("wrote", path, flush=True)
    json.dump(summary, open(f"{OUT}/summary.json", "w"), indent=1)
