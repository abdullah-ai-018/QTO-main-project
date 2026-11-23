"""Two-part eval against an estimator's marked-up sheets: wall geometry, then wall types.

    docker compose exec -T -w /app backend python scripts/eval_walls_vs_markups.py <plan-set-slug> [A-101.00 ...]

Needs data/plansets/<slug>/plans.pdf and markups.pdf (git-ignored client data). Offline: no AI calls.

For every markup page with a wall type legend (evals/markup_truth.py reads it):
1. Find the plan sheet: the sheet number OCR'd from the markup's title block.
2. Align the markup image onto the plan sheet (scripts/markup_overlay.py: ORB + RANSAC).
3. Truth: one stroke mask per legend row ("2a", "2a MR", "7"), warped onto the plan.
4. Ours: the app's vector wall detection, with the legend's tags as the tag map, so printed tags give
   types exactly as in the app (tag symbol filter included).
5. Score (markup_truth.score):
   geometry - precision_lf, recall_lf, false_lf, missed_lf (is the line a wall, is its length found)
   types    - per type: truth LF, LF we found, LF we typed, LF we typed right; coverage and accuracy
              are measured on found walls only, so a geometry miss is not counted twice.
   check    - the estimator's own legend total next to the truth LF we measured, per type: a big gap
              means the truth itself is off (alignment, scale), not our detection.
Writes data/benchmark/eval/<slug>.json, <slug>.md and <sheet>_eval.png overlays.
"""

import json
import os
import re
import sys
import time

import cv2
import fitz
import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import markup_overlay  # noqa: E402

from app.services.detection.wall_detect import detect  # noqa: E402
from app.services.documents.ocr import ocr_image  # noqa: E402
from app.services.documents.pdf_processing import detect_scale, guess_sheet_info, page_text  # noqa: E402
from evals import markup_truth as mt  # noqa: E402

DPI = 100        # plan render for alignment and scoring
LEGEND_DPI = 150  # markup render for reading the legend
OUT = "/app/data/benchmark/eval"
SHEET_RE = re.compile(r"\b([A-Z]{1,2}-?\d{3}(?:\.\d{2})?)\b")


def render(page, dpi):
    pix = page.get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72))
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()


def norm(sheet: str) -> str:
    return sheet.replace(" ", "").upper().rstrip(".").removesuffix(".00")


def ocr_crop(rgb, x0, y0, x1, y1):
    x0, y0 = max(0, int(x0)), max(0, int(y0))
    words = ocr_image(rgb[y0:int(y1), x0:int(x1)])
    for w in words:
        b = w["box"]
        w["box"] = [b[0] + x0, b[1] + y0, b[2] + x0, b[3] + y0]
    return words


def read_legend(mk_page):
    """Legend rows and the legend's box (LEGEND_DPI px), or ([], None) when the page has no wall legend."""
    rgb = render(mk_page, LEGEND_DPI)
    sw = mt.swatches(rgb)
    cols: dict[int, list] = {}
    for s in sw:
        cols.setdefault(round(s["box"][0] / 12), []).append(s)
    if not cols:
        return [], None, rgb
    col = max(cols.values(), key=len)
    if len(col) < 2:
        return [], None, rgb
    H, W = rgb.shape[:2]
    x1 = max(s["box"][2] for s in col) + 8
    x0 = max(0, min(s["box"][0] for s in col) - int(W * 0.40))
    y0 = max(0, min(s["box"][1] for s in col) - 20)
    y1 = min(H, max(s["box"][3] for s in col) + 20)
    rows = mt.legend_rows(col, ocr_crop(rgb, x0, y0, x1, y1), max_text_px=int(W * 0.40))
    if not rows:
        return [], None, rgb
    # The legend frame: from the leftmost row word to the swatches.
    return rows, [x0, y0, x1, y1], rgb


def read_sheet_number(rgb, numbers: set[str]):
    """The sheet number in the title block (bottom-right), among the plan set's sheet numbers."""
    H, W = rgb.shape[:2]
    for crop in ((W * 0.82, H * 0.70, W, H), (W * 0.70, H * 0.55, W, H)):
        for w in ocr_crop(rgb, *crop):
            for m in SHEET_RE.finditer(w["text"].upper().replace(" ", "")):
                if norm(m.group(1)) in numbers:
                    return norm(m.group(1))
    return None


def eval_page(slug, plans, plan_index, mk_page, rows, legend_box):
    pg = plans[plan_index]
    scale = detect_scale(page_text(pg))
    if not scale:
        return {"error": "no scale on the plan sheet"}
    ppf = DPI * scale[1]
    plan = render(pg, DPI)
    mk = render(mk_page, 72 * plan.shape[1] / mk_page.rect.width)  # same pixel width as the plan
    M, inliers, good = markup_overlay.align(plan, mk)
    if M is None or inliers < 30:
        return {"error": f"alignment failed ({inliers} inliers of {good})"}

    f = mk.shape[1] / (mk_page.rect.width * LEGEND_DPI / 72)  # legend px -> markup render px
    lb = [int(v * f) for v in legend_box]
    H, W = mk.shape[:2]
    title = [int(W * 0.84), 0, W, H]  # title block strip: stamps and logos are coloured
    masks = mt.type_masks(mk, rows, [lb, title])
    masks = {k: cv2.warpAffine(v, M, (plan.shape[1], plan.shape[0]), flags=cv2.INTER_NEAREST)
             for k, v in masks.items()}

    tags = {r["tag"].lower(): r["tag"] for r in rows}
    res = detect(pg, DPI, ppf, tag_map=tags, skip_light=True, max_thk_in=12)  # same settings as the app
    walls = res["walls"]
    for w in walls:
        w["tag"] = w.get("tag")  # set by printed tags (symbol filter applied)
    xs = [p[0] for w in walls for p in w["points"]] or [0]
    ys = [p[1] for w in walls for p in w["points"]] or [0]
    area = np.zeros(plan.shape[:2], np.uint8)
    area[int(np.percentile(ys, 2)):int(np.percentile(ys, 98)), int(np.percentile(xs, 2)):int(np.percentile(xs, 98))] = 255

    sc = mt.score(walls, masks, ppf, area)
    # Each wall with its truth label, for studying what the false walls are (scope rules).
    tol = max(2, int(ppf * 0.75))
    near = np.zeros(plan.shape[:2], np.uint8)
    for m in masks.values():
        near = np.maximum(near, m)
    near = cv2.dilate(cv2.bitwise_and(near, area), np.ones((2 * tol + 1, 2 * tol + 1), np.uint8))
    labelled = []
    for w in walls:
        (x1, y1), (x2, y2) = w["points"]
        xs_, ys_ = mt.sample_line(x1, y1, x2, y2, plan.shape)
        if not len(xs_) or (area[ys_, xs_] > 0).mean() < 0.5:
            continue
        labelled.append({**w, "in_scope": bool((near[ys_, xs_] > 0).mean() > 0.6)})
    json.dump({"ppf": ppf, "walls": labelled}, open(f"{OUT}/{slug}_{norm(guess_sheet_info(pg)[0])}_walls.json", "w"))
    check = {}
    for r in rows:
        key = r["key"]
        got = sc["types"]["per_type"].get(key, {}).get("truth_lf")
        if r["qty"] is not None and got is not None:
            check[key] = {"legend_lf": r["qty"], "measured_lf": got,
                          "ratio": round(got / r["qty"], 2) if r["qty"] else None}
    st = res["stats"]
    sc["tags"] = {k: st.get(k) for k in ("tag_candidates", "tag_dropped", "tag_dropped_why", "tag_symbol", "tagged")}
    sc["check"] = check
    sc["alignment"] = {"inliers": inliers, "matches": good}
    _overlay(slug, guess_sheet_info(pg)[0], plan, masks, rows, walls, ppf)
    return sc


def _overlay(slug, sheet, plan, masks, rows, walls, ppf):
    over = (plan * 0.55 + 255 * 0.45).astype(np.uint8)
    colour = {r["key"]: r["color"] for r in rows}
    for k, m in masks.items():
        over[m > 0] = colour.get(k, (255, 170, 0))
    tol = max(2, int(ppf * 0.75))
    near = {k.split()[0].lower(): cv2.dilate(m, np.ones((2 * tol + 1, 2 * tol + 1), np.uint8)) for k, m in masks.items()}
    anym = np.zeros(plan.shape[:2], np.uint8)
    for m in near.values():
        anym = np.maximum(anym, m)
    for w in walls:
        (x1, y1), (x2, y2) = w["points"]
        xs, ys = mt.sample_line(x1, y1, x2, y2, plan.shape)
        if not len(xs):
            continue
        on = (anym[ys, xs] > 0).mean() > 0.6
        t = (w.get("tag") or "").lower()
        right = on and t and t in near and (near[t][ys, xs] > 0).mean() > 0.6
        col = (0, 150, 0) if right else (230, 140, 0) if on else (210, 0, 0)  # typed right / found / false
        cv2.line(over, (int(x1), int(y1)), (int(x2), int(y2)), col, 2)
    cv2.imwrite(f"{OUT}/{slug}_{sheet}_eval.png", cv2.cvtColor(over, cv2.COLOR_RGB2BGR))


def report_md(slug, results) -> str:
    lines = [f"# Wall eval: {slug}", "",
             "Truth: the estimator's marked-up sheets (one colour per wall type, read from their legend).",
             "Ours: vector wall detection with printed tags only (no AI). Overlay: green = typed right, "
             "orange = wall found but untyped or mistyped, red = not in the estimator's takeoff.", "",
             "## Geometry", "",
             "| Sheet | Truth LF | Our LF | Precision | Recall | False LF | Missed LF |", "|---|---|---|---|---|---|---|"]
    for r in results:
        g = r.get("geometry") or {}
        if r.get("error"):
            lines.append(f"| {r['sheet']} | error: {r['error']} | | | | | |")
            continue
        lines.append(f"| {r['sheet']} | {g['truth_lf']:,} | {g['our_lf']:,} | {g['precision_lf']:.0%} | "
                     f"{g['recall_lf']:.0%} | {g['false_lf']:,} | {g['missed_lf']:,} |")
    lines += ["", "## Wall types (on walls we found)", "",
              "| Sheet | Coverage (typed) | Accuracy (typed right) | Tags kept / candidates | Tag symbol |",
              "|---|---|---|---|---|"]
    for r in results:
        if r.get("error"):
            continue
        t, tg = r["types"], r["tags"]
        lines.append(f"| {r['sheet']} | {t['coverage']:.0%} | {t['accuracy']:.0%} | "
                     f"{(tg['tag_candidates'] or 0) - (tg['tag_dropped'] or 0)} / {tg['tag_candidates'] or 0} | "
                     f"{tg['tag_symbol'] or '-'} |")
    lines += ["", "## Per type", "",
              "Truth check: the stroke LF we measured against the estimator's own legend total. 'off' (outside",
              "0.7x-1.4x, or no legend number read) means that type's truth is unreliable, usually two legend",
              "colours too close to tell apart (2a / 2a MR). Geometry and type accuracy compare tags, so a mix-up",
              "between a type and its MR variant does not change them.", "",
              "| Sheet | Type | Estimator legend LF | Truth LF (stroke) | Truth check | Our vector LF on it | Found LF | Typed LF | Typed right LF |",
              "|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        if r.get("error"):
            continue
        for k, v in r["types"]["per_type"].items():
            leg = r["check"].get(k, {}).get("legend_lf", "-")
            ratio = r["check"].get(k, {}).get("ratio")
            ok = "ok" if ratio and 0.7 <= ratio <= 1.4 else "off"
            lines.append(f"| {r['sheet']} | {k} | {leg} | {v['truth_lf']} | {ok}{f' ({ratio}x)' if ratio else ''} | "
                         f"{v['ours_on_type_lf']} | {v['found_lf']} | {v['typed_lf']} | {v['right_lf']} |")
    return "\n".join(lines) + "\n"


def main(slug, only=None):
    os.makedirs(OUT, exist_ok=True)
    plans = fitz.open(f"/app/data/plansets/{slug}/plans.pdf")
    marks = fitz.open(f"/app/data/plansets/{slug}/markups.pdf")
    numbers = {}
    for i, pg in enumerate(plans):
        n, _ = guess_sheet_info(pg)
        if n:
            numbers[norm(n)] = i
    results = []
    for mi, mk_page in enumerate(marks):
        t = time.time()
        rows, box, rgb = read_legend(mk_page)
        if not rows:
            print(f"markup page {mi + 1}: no wall type legend, skipped", flush=True)
            continue
        sheet = read_sheet_number(rgb, set(numbers))
        if not sheet or (only and sheet not in {norm(s) for s in only}):
            print(f"markup page {mi + 1}: sheet {sheet or 'not found'}, skipped", flush=True)
            continue
        r = {"sheet": sheet, "markup_page": mi + 1, "legend": [{k: v for k, v in x.items() if k != "box"} for x in rows]}
        try:
            r.update(eval_page(slug, plans, numbers[sheet], mk_page, rows, box))
        except Exception as e:  # one bad sheet must not stop the run
            r["error"] = f"{type(e).__name__}: {e}"
        results.append(r)
        g = r.get("geometry") or {}
        print(f"markup page {mi + 1} -> {sheet}: {len(rows)} types, "
              f"{'error: ' + r['error'] if r.get('error') else 'precision %.2f recall %.2f coverage %.2f accuracy %.2f' % (g.get('precision_lf', 0), g.get('recall_lf', 0), r['types']['coverage'], r['types']['accuracy'])}"
              f" ({time.time() - t:.0f}s)", flush=True)
    json.dump({"slug": slug, "sheets": results}, open(f"{OUT}/{slug}.json", "w"), indent=1, default=str)
    open(f"{OUT}/{slug}.md", "w").write(report_md(slug, results))
    print(f"wrote {OUT}/{slug}.json and {slug}.md")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:] or None)
