"""Clean view of a floor plan: only the plan itself, as a transparent picture with its lines, text and colour marks kept sharp.

The sheet image keeps its size, so every saved trace still lines up. What changes is what is shown:
  * the page border, the title block and the notes along the sides are not drawn (they are not the plan),
  * the paper tint and faint grey noise become transparent,
  * the lines and text of the plan are drawn light, sharper and a little stronger; colour marks (tags, legends, traces) keep
    their colour.
The plan is found from the drawing itself: the largest dense cluster of linework once the page frame is removed. Nothing is
sent to a model and nothing is stored in the takeoff; the result is a picture and the box (in sheet pixels) the plan sits in.
The original sheet image is never touched.
"""

import cv2
import numpy as np

FRAME_LINE = 0.6   # a straight line this long (share of the page side) is the page frame or a title block rule
SIDE_STRIP = 0.2   # a cluster that lies wholly inside this outer share of the page width is side matter, not the plan
KEEP_SHARE = 0.06  # a cluster this big, against the biggest, belongs to the plan too (a plan drawn in two parts)
TITLE_SIDE = 0.75   # ... and its middle lies right of this share of the page width (a column of stacked plans does not)
TITLE_SPAN = 0.55   # a cluster this long (share of the page side), at the right or bottom, is the title block or the notes column
TITLE_COLUMN = 0.17  # nothing small is kept that starts in this outer share of the page width (the title block column)
STROKE = 25         # a straight run this long (pixels on the small copy) is drawing, not lettering
TEXT_ONLY = 0.02    # a cluster with less than this share of straight strokes is a block of text
PAD = 0.012        # breathing room around the plan, share of the longer side
ANALYSIS_SIDE = 1600  # the plan is found on a copy this many pixels on its longer side: fast, and the result scales back
SMALL_SHARE = 0.08    # a cluster this small, against the plan, inside the plan's box is part of it (a tag, a dimension)

CLEAN_VERSION = 3  # raise it when this file changes what the clean picture looks like: saved pictures of older versions are dropped
INK_COLOUR = (240, 238, 236)  # BGR of the drawing's own lines on a dark canvas: a light grey, easy on the eyes
THICKEN = 0.72                # below 1 makes thin lines a little stronger


def _ink(img: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(dark or coloured pixels, coloured pixels) as 0/255 masks."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    colour = ((hsv[:, :, 1] > 70) & (hsv[:, :, 2] > 60)).astype(np.uint8) * 255
    dark = (gray < 175).astype(np.uint8) * 255
    return cv2.bitwise_or(dark, colour), colour


def _without_frame(ink: np.ndarray) -> np.ndarray:
    """The ink with the page frame and long title block rules taken out, so they do not join the plan to the margins."""
    h, w = ink.shape
    out = ink.copy()
    for size, shape in (((max(15, int(w * FRAME_LINE)), 1), "h"), ((1, max(15, int(h * FRAME_LINE))), "v")):
        lines = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, size))
        lines = cv2.dilate(lines, np.ones((5, 5), np.uint8))
        out[lines > 0] = 0
    return out


def _find(img: np.ndarray) -> tuple[tuple[int, int, int, int], np.ndarray]:
    """(box, mask) of the plan on the small copy: the clusters that make up the plan, and the pixels they cover."""
    h, w = img.shape[:2]
    ink, _ = _ink(img)
    ink = _without_frame(ink)
    reach = max(9, int(max(h, w) * 0.012))
    joined = cv2.dilate(ink, cv2.getStructuringElement(cv2.MORPH_RECT, (reach, reach)))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(joined, 8)
    if count <= 1:
        return (0, 0, w, h), np.full((h, w), 255, np.uint8)
    weight = {}
    for n in range(1, count):
        x, y, bw, bh, _area = stats[n]
        weight[n] = int(np.count_nonzero(ink[y:y + bh, x:x + bw][labels[y:y + bh, x:x + bw] == n]))
    for n in list(weight):  # a title block runs most of the page height at one side, or most of the width along the bottom
        x, y, bw, bh, _ = stats[n]
        if (bh >= h * TITLE_SPAN and x + bw / 2 >= w * TITLE_SIDE) or (bw >= w * TITLE_SPAN and y + bh / 2 >= h * 0.8):
            del weight[n]
    if not weight:
        return (0, 0, w, h), np.full((h, w), 255, np.uint8)
    best = max(weight, key=weight.get)
    straight = cv2.bitwise_or(cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, STROKE), np.uint8)),
                              cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((STROKE, 1), np.uint8)))
    keep = [best]
    for n, amount in weight.items():
        if n == best or amount < weight[best] * KEEP_SHARE:
            continue
        x, y, bw, bh, _ = stats[n]
        if x >= w * (1 - SIDE_STRIP) or x + bw <= w * SIDE_STRIP:
            continue  # sits in a side strip: notes or the title block
        mine = labels[y:y + bh, x:x + bw] == n
        if np.count_nonzero(straight[y:y + bh, x:x + bw][mine]) < TEXT_ONLY * amount:
            continue  # a block of text with no drawing in it (notes): not the plan
        keep.append(n)
    near = cv2.dilate(np.isin(labels, keep).astype(np.uint8) * 255, np.ones((reach * 3, reach * 3), np.uint8)) > 0
    for n, amount in weight.items():  # a tag, a dimension or a plan title next to the plan belongs to it
        if n not in keep and amount <= weight[best] * SMALL_SHARE:
            x, y, bw, bh, _ = stats[n]
            if x >= w * (1 - TITLE_COLUMN):
                continue  # the title block's own column
            if near[y:y + bh, x:x + bw][labels[y:y + bh, x:x + bw] == n].any():
                keep.append(n)
    mask = np.isin(labels, keep).astype(np.uint8) * 255
    box = (min(stats[n][0] for n in keep), min(stats[n][1] for n in keep),
           max(stats[n][0] + stats[n][2] for n in keep), max(stats[n][1] + stats[n][3] for n in keep))
    return box, mask


def clean(img: np.ndarray) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    """The plan alone as a transparent picture (BGRA, same size as the sheet) and the plan's box in image pixels.

    The paper is removed: every pixel is only as opaque as it is dark or coloured. Lines and text are drawn light, so they
    read on the viewer's dark canvas, and are sharpened and slightly thickened; colour marks keep their colour at full
    strength. Outside the plan (title block, notes, frame) nothing is drawn at all."""
    h, w = img.shape[:2]
    factor = min(1.0, ANALYSIS_SIDE / max(h, w))
    small = cv2.resize(img, (max(1, int(w * factor)), max(1, int(h * factor))), interpolation=cv2.INTER_AREA) if factor < 1.0 else img
    box, small_mask = _find(small)
    pad = int(max(small.shape[:2]) * PAD)
    small_mask = cv2.dilate(small_mask, np.ones((pad * 2 + 1, pad * 2 + 1), np.uint8))
    mask = cv2.resize(small_mask, (w, h), interpolation=cv2.INTER_NEAREST) > 0

    out = np.zeros((h, w, 4), np.uint8)
    rows, cols = np.where(mask.any(axis=1))[0], np.where(mask.any(axis=0))[0]
    if rows.size and cols.size:  # only the plan's own area is worked on: the rest stays fully transparent
        r0, r1, c0, c1 = int(rows[0]), int(rows[-1]) + 1, int(cols[0]), int(cols[-1]) + 1
        part, keep = img[r0:r1, c0:c1], mask[r0:r1, c0:c1]
        gray = cv2.cvtColor(part, cv2.COLOR_BGR2GRAY).astype(np.float32)
        hsv = cv2.cvtColor(part, cv2.COLOR_BGR2HSV).astype(np.float32)
        dark = np.clip((225.0 - gray) / 140.0, 0.0, 1.0)
        tint = np.clip((hsv[:, :, 1] - 60.0) / 110.0, 0.0, 1.0) * (hsv[:, :, 2] > 70)
        strength = np.maximum(dark, tint)
        sharp = np.clip(strength + 0.7 * (strength - cv2.GaussianBlur(strength, (0, 0), 1.4)), 0.0, 1.0)
        alpha = np.power(sharp, THICKEN)
        alpha[~keep] = 0.0
        peak = np.maximum(part.max(axis=2, keepdims=True).astype(np.float32), 1.0)
        vivid = part.astype(np.float32) / peak * 255.0        # the colour of a mark at full brightness
        mix = tint[:, :, None]
        colour = np.empty_like(vivid)
        colour[:] = INK_COLOUR
        colour = colour * (1.0 - mix) + vivid * mix
        out[r0:r1, c0:c1] = np.dstack([np.clip(colour, 0, 255), np.clip(alpha * 255.0, 0, 255)]).astype(np.uint8)
    x0, y0, x1, y1 = (int(v / factor) for v in box)
    big = int(max(h, w) * PAD)
    return out, (max(0, x0 - big), max(0, y0 - big), min(w, x1 + big), min(h, y1 + big))
