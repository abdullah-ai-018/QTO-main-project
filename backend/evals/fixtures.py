"""Synthetic eval inputs, built in code so no binaries are committed: the seed's demo plan as a
vector PDF, the same plan as a tilted noisy scan, and its true wall centrelines."""

import cv2
import fitz
import numpy as np

from app.seed import DEMO_DIAGONAL, DEMO_DOORS, DEMO_WALLS, sample_plan_pdf

DPI = 150
PPF = DPI * 0.125  # demo sheet is 1/8" = 1'-0"
ORIGIN_PT = 250  # where sample_plan_pdf puts the building's (0, 0), in page points
DOOR_FT = 3.0


def demo_page() -> fitz.Page:
    return fitz.open(stream=sample_plan_pdf(), filetype="pdf")[0]


def _tilt(tilt_deg: float) -> np.ndarray:
    """The affine matrix demo_scan applies (36 x 24 in sheet at DPI)."""
    w, h = 36 * DPI, 24 * DPI
    return cv2.getRotationMatrix2D((w / 2, h / 2), -tilt_deg, 1.0)


def demo_scan(tilt_deg: float = 0.0, seed: int = 1) -> np.ndarray:
    """Floor plan page rendered to grey, tilted (counter-clockwise for +deg), blurred and noisy."""
    pix = demo_page().get_pixmap(dpi=DPI, colorspace=fitz.csGRAY)
    g = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width).copy()
    h, w = g.shape
    g = cv2.warpAffine(g, _tilt(tilt_deg), (w, h), borderValue=255)
    g = cv2.GaussianBlur(g, (5, 5), 1.2)
    noise = np.random.default_rng(seed).normal(0, 14, g.shape)
    return np.clip(g.astype(np.int16) + noise, 0, 255).astype(np.uint8)


def demo_walls_px(tilt_deg: float = 0.0) -> list[dict]:
    """True wall centrelines of the demo plan in sheet pixels, split where doors cut them, tilted
    like demo_scan(tilt_deg)."""
    o = ORIGIN_PT * DPI / 72
    px = lambda x, y: [o + x * PPF, o + y * PPF]  # noqa: E731
    out = []
    for x1, y1, x2, y2, t in DEMO_WALLS:
        cuts = sorted(dx for dx, dy in DEMO_DOORS if y1 == y2 == dy)
        start = min(x1, x2)
        for dx in cuts + [None]:
            end = max(x1, x2) if dx is None else dx - DOOR_FT / 2
            if y1 == y2:
                out.append({"points": [px(start, y1), px(end, y1)], "thickness_in": t})
            else:
                out.append({"points": [px(x1, y1), px(x2, y2)], "thickness_in": t})
                break
            if dx is not None:
                start = dx + DOOR_FT / 2
    (ax, ay), (bx, by), t = DEMO_DIAGONAL
    out.append({"points": [px(ax, ay), px(bx, by)], "thickness_in": t})
    if tilt_deg:
        M = _tilt(tilt_deg)
        for w in out:
            w["points"] = (np.array(w["points"]) @ M[:, :2].T + M[:, 2]).tolist()
    return out
