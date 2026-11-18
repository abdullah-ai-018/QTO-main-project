"""Put an estimator's flattened markup page on top of the matching plan sheet and score our walls.

    docker compose run --rm -T backend python scripts/markup_overlay.py <plan-set-slug> A-103

1. Render both pages, find ORB features, match them, and fit a similarity transform (scale,
   rotation, shift) with RANSAC: the markup export is the same sheet, resized onto another paper size.
2. Estimator markups are the saturated colours on the markup image (plans are black, white, grey).
   Warp that colour mask onto the plan sheet.
3. A detected wall counts as "in the estimator's takeoff" when most of its centreline lies on
   markup colour. Precision = matched LF / our LF. Recall = estimator markup skeleton length near
   any of our walls / total markup skeleton length, both measured inside the building area.
Writes data/benchmark/<slug>/<sheet>_overlay.png and returns the numbers as JSON.
"""

import json
import sys

import cv2
import fitz
import numpy as np

from app.services.detection.wall_detect import detect
from app.services.documents.pdf_processing import detect_scale, guess_sheet_info, page_text

DPI = 75  # plan render for matching and scoring; ppf scales with it


def render(page, dpi):
    pix = page.get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72))
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()


def find_plan_page(doc, sheet):
    key = sheet.replace(" ", "").upper()
    for i, pg in enumerate(doc):
        n, _ = guess_sheet_info(pg)
        if n.replace(" ", "").upper().rstrip(".").removesuffix(".00") == key.removesuffix(".00"):
            return i
    return None


def find_markup_page(slug, sheet):
    mk = json.load(open(f"/app/data/benchmark/{slug}/markups.json"))
    for p in mk["pages"]:
        if p["sheet"].replace(" ", "").upper().removesuffix(".00") == sheet.upper().removesuffix(".00"):
            return p["page"] - 1
    return None


def align(plan_rgb, mk_rgb):
    """Similarity transform mapping markup pixels -> plan pixels."""
    g1 = cv2.cvtColor(plan_rgb, cv2.COLOR_RGB2GRAY)
    g2 = cv2.cvtColor(mk_rgb, cv2.COLOR_RGB2GRAY)
    orb = cv2.ORB_create(nfeatures=12000, scaleFactor=1.2, nlevels=10)
    k1, d1 = orb.detectAndCompute(g1, None)
    k2, d2 = orb.detectAndCompute(g2, None)
    matches = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(d2, d1, k=2)
    good = [m for m, n in (p for p in matches if len(p) == 2) if m.distance < 0.8 * n.distance]
    src = np.float32([k2[m.queryIdx].pt for m in good])
    dst = np.float32([k1[m.trainIdx].pt for m in good])
    M, inl = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=4, maxIters=20000)
    return M, int(inl.sum()) if inl is not None else 0, len(good)


def colour_mask(rgb):
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    return ((hsv[:, :, 1] > 90) & (hsv[:, :, 2] > 60)).astype(np.uint8) * 255


def main(slug, sheet):
    plans = fitz.open(f"/app/data/plansets/{slug}/plans.pdf")
    marks = fitz.open(f"/app/data/plansets/{slug}/markups.pdf")
    pi, mi = find_plan_page(plans, sheet), find_markup_page(slug, sheet)
    if pi is None or mi is None:
        return {"sheet": sheet, "error": f"page not found (plan {pi}, markup {mi})"}
    pg = plans[pi]
    scale = detect_scale(page_text(pg))
    if not scale:
        return {"sheet": sheet, "error": "no scale"}
    ppf = DPI * scale[1]
    plan = render(pg, DPI)
    mk_page = marks[mi]
    mk = render(mk_page, 72 * plan.shape[1] / mk_page.rect.width)  # same pixel width as the plan
    M, inliers, good = align(plan, mk)
    if M is None or inliers < 30:
        return {"sheet": sheet, "error": f"alignment failed ({inliers} inliers of {good})"}
    s = float(np.hypot(M[0, 0], M[1, 0]))
    gt = cv2.warpAffine(colour_mask(mk), M, (plan.shape[1], plan.shape[0]), flags=cv2.INTER_NEAREST)
    gt = cv2.dilate(gt, np.ones((3, 3), np.uint8))
    # Estimator lines are long; legend text and colour swatches are small blobs. Keep only the lines.
    n, lab, st, _ = cv2.connectedComponentsWithStats(gt, connectivity=8)
    keep = np.zeros(n, bool)
    keep[1:] = np.maximum(st[1:, 2], st[1:, 3]) >= ppf * 3
    gt = np.where(keep[lab], 255, 0).astype(np.uint8)

    res = detect(pg, DPI, ppf, skip_light=True, max_thk_in=12)  # same settings as the app
    walls = res["walls"]
    xs = [p[0] for w in walls for p in w["points"]] or [0]
    ys = [p[1] for w in walls for p in w["points"]] or [0]
    # Building area: where our walls are, so legend swatches and notes don't count as missed walls.
    area = np.zeros_like(gt)
    area[int(np.percentile(ys, 2)):int(np.percentile(ys, 98)), int(np.percentile(xs, 2)):int(np.percentile(xs, 98))] = 255
    gt_in = cv2.bitwise_and(gt, area)

    tol = max(2, int(ppf * 0.75))  # 9 inches either side of the centreline
    gt_near = cv2.dilate(gt_in, np.ones((2 * tol + 1, 2 * tol + 1), np.uint8))
    ours = np.zeros_like(gt)
    matched_lf = total_lf = 0.0
    for w in walls:
        (x1, y1), (x2, y2) = w["points"]
        n = max(2, int(np.hypot(x2 - x1, y2 - y1)))
        xs_, ys_ = np.linspace(x1, x2, n).astype(int), np.linspace(y1, y2, n).astype(int)
        ok = (xs_ >= 0) & (ys_ >= 0) & (xs_ < gt.shape[1]) & (ys_ < gt.shape[0])
        hit = gt_near[ys_[ok], xs_[ok]] > 0
        w["in_scope"] = bool(hit.mean() > 0.6) if hit.size else False
        total_lf += w["length_ft"]
        matched_lf += w["length_ft"] if w["in_scope"] else 0
        cv2.line(ours, (int(x1), int(y1)), (int(x2), int(y2)), 255, 1)
    skel = _thin(gt_in)
    ours_near = cv2.dilate(ours, np.ones((2 * tol + 1, 2 * tol + 1), np.uint8))
    gt_len = float((skel > 0).sum())
    covered = float(((skel > 0) & (ours_near > 0)).sum())

    over = plan.copy()
    over[gt > 0] = (0.5 * over[gt > 0] + 0.5 * np.array([255, 170, 0])).astype(np.uint8)
    for w in walls:
        (x1, y1), (x2, y2) = w["points"]
        cv2.line(over, (int(x1), int(y1)), (int(x2), int(y2)), (0, 160, 0) if w["in_scope"] else (220, 0, 0), 2)
    cv2.imwrite(f"/app/data/benchmark/{slug}/{sheet}_overlay.png", cv2.cvtColor(over, cv2.COLOR_RGB2BGR))
    json.dump(walls, open(f"/app/data/benchmark/{slug}/{sheet}_walls.json", "w"))
    return {"sheet": sheet, "scale": scale[0], "inliers": inliers, "matches": good, "markup_scale": round(s, 4),
            "our_lf": round(total_lf), "matched_lf": round(matched_lf),
            "precision": round(matched_lf / total_lf, 3) if total_lf else 0,
            "recall": round(covered / gt_len, 3) if gt_len else 0, "estimator_px": int(gt_len)}


def _thin(mask):
    """Morphological skeleton (fallback when opencv-contrib's thinning is missing)."""
    skel = np.zeros_like(mask)
    el = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))
    img = mask.copy()
    while cv2.countNonZero(img):
        eroded = cv2.erode(img, el)
        skel |= cv2.subtract(img, cv2.dilate(eroded, el))
        img = eroded
    return skel


if __name__ == "__main__":
    slug = sys.argv[1]
    for sh in sys.argv[2:]:
        print(json.dumps(main(slug, sh)), flush=True)
