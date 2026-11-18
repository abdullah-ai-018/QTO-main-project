"""Compare two versions of a drawing: line the new sheet up on the old one, then show what was removed
(red), what was added (green) and what stayed (grey), and list the changed areas.

Alignment: ORB features matched between the sheets and a similarity transform (shift, turn, scale)
fitted with RANSAC, so a revision re-exported at another size or slightly shifted still lines up.
"""

import cv2
import numpy as np

INK = 160  # darker than this is linework
MIN_INLIERS = 25
GREY, RED, GREEN = (190, 190, 190), (220, 38, 38), (22, 163, 74)


def align(old: np.ndarray, new: np.ndarray) -> tuple[np.ndarray | None, int, int]:
    """Similarity transform mapping new-sheet pixels onto old-sheet pixels: (2x3 matrix, inliers, matches)."""
    orb = cv2.ORB_create(nfeatures=12000, scaleFactor=1.2, nlevels=10)
    k1, d1 = orb.detectAndCompute(old, None)
    k2, d2 = orb.detectAndCompute(new, None)
    if d1 is None or d2 is None:
        return None, 0, 0
    matches = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(d2, d1, k=2)
    good = [m for m, n in (p for p in matches if len(p) == 2) if m.distance < 0.8 * n.distance]
    if len(good) < MIN_INLIERS:
        return None, 0, len(good)
    src = np.float32([k2[m.queryIdx].pt for m in good])
    dst = np.float32([k1[m.trainIdx].pt for m in good])
    M, inl = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=4, maxIters=20000)
    return M, int(inl.sum()) if inl is not None else 0, len(good)


def compare(old: np.ndarray, new: np.ndarray, merge_px: int = 20, min_px: int = 25, tol_px: int = 2) -> dict:
    """old, new: grey sheet images. Returns {png, regions, inliers, scale, changed_pct} in old-sheet pixels.
    merge_px joins nearby changes into one region; tol_px forgives anti-aliasing and small misalignment."""
    M, inliers, matches = align(old, new)
    if M is None or inliers < MIN_INLIERS:
        raise ValueError(f"Could not line the two sheets up ({inliers} of {matches} matching points). "
                         "Are they the same drawing?")
    h, w = old.shape
    moved = cv2.warpAffine(new, M, (w, h), flags=cv2.INTER_LINEAR, borderValue=255)
    ink_old, ink_new = old < INK, moved < INK
    k = np.ones((2 * tol_px + 1, 2 * tol_px + 1), np.uint8)
    removed = ink_old & ~cv2.dilate(ink_new.astype(np.uint8), k).astype(bool)
    added = ink_new & ~cv2.dilate(ink_old.astype(np.uint8), k).astype(bool)

    img = np.full((h, w, 3), 255, np.uint8)
    img[ink_old | ink_new] = GREY
    img[removed] = RED
    img[added] = GREEN

    changed = (removed | added).astype(np.uint8)
    blobs = cv2.dilate(changed, np.ones((merge_px, merge_px), np.uint8))
    n, labels, st, _ = cv2.connectedComponentsWithStats(blobs, connectivity=8)
    regions = []
    for i in range(1, n):
        x, y, bw, bh, _ = st[i]
        inside = labels[y:y + bh, x:x + bw] == i
        a, r = int((added[y:y + bh, x:x + bw] & inside).sum()), int((removed[y:y + bh, x:x + bw] & inside).sum())
        if a + r >= min_px:
            regions.append({"box": [int(x), int(y), int(x + bw), int(y + bh)], "added_px": a, "removed_px": r})
    regions.sort(key=lambda g: -(g["added_px"] + g["removed_px"]))
    ok, png = cv2.imencode(".png", cv2.cvtColor(img, cv2.COLOR_RGB2BGR))
    ink = int((ink_old | ink_new).sum()) or 1
    return {
        "png": png.tobytes(),
        "regions": regions[:200],
        "inliers": inliers,
        "scale": round(float(np.hypot(M[0, 0], M[1, 0])), 4),
        "changed_pct": round(100 * float(changed.sum()) / ink, 2),
    }


def affected_items(items: list, regions: list[dict], pad_px: float) -> list[str]:
    """Ids of takeoff items whose extent touches a changed region (padded): they may need redoing."""
    out = []
    for it in items:
        xs, ys = [p[0] for p in it.points], [p[1] for p in it.points]
        if not xs:
            continue
        x0, y0, x1, y1 = min(xs) - pad_px, min(ys) - pad_px, max(xs) + pad_px, max(ys) + pad_px
        if any(x0 <= g["box"][2] and g["box"][0] <= x1 and y0 <= g["box"][3] and g["box"][1] <= y1 for g in regions):
            out.append(it.id)
    return out
