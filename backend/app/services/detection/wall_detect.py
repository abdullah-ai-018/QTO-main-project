"""Phase 3: find walls in a vector PDF page, without any ML.

Idea: a wall in a floor plan is two parallel lines a wall-thickness apart (or a thin filled
rectangle). We pull every straight line out of the PDF, group lines by angle, pair lines that
are parallel and 2.5"-14" apart, and turn each pair into a centerline. Then we clean up:
merge broken pieces, drop "ladders" (stairs, hatching), snap ends at corners and T joints,
and attach wall tags (A1, B2...) found in the drawing text.

All geometry below is in sheet-image pixels; `ppf` (pixels per foot) converts to real size.
"""

import math
import statistics
from collections import Counter
from dataclasses import dataclass, field

import fitz

from app.services.detection.detect_stats import validate_stats
from app.services.detection.tag_symbols import tag_words
from app.services.documents.pdf_processing import fix_text

ANGLE_BUCKET_DEG = 0.5
ANGLE_TOL_DEG = 1.0

# --- cleanup thresholds (all in real units, so they hold at any render DPI) ---
# Ladders (stair treads, hatching) are told from rows of real partitions by STEP vs THICKNESS, not
# length: treads are 36-48" wide, the same as short partitions. Pairing tread lines makes "walls"
# as thick as the going (~11") that repeat every ~2 goings, so step ~ 2x thickness. Partitions in a
# row (closets, chases) are ~5" thick and 24"+ apart: step ~ 5x thickness.
LADDER_MAX_MEMBER_FT = 8.0       # widest stair tread / hatch stroke considered
LADDER_MAX_STEP_PER_THICKNESS = 3.0
LADDER_MIN_RUN = 4
LADDER_MAX_SPACING_FACTOR = 2.2  # x max wall thickness (also applies)
DASH_MIN_RUN = 4
DASH_MAX_LEN_FT = 4.0
DASH_MAX_GAP_FT = 3.0
DASH_BIN_FRACTION = 0.5          # bin width as a fraction of the narrowest wall (2.5")


@dataclass
class Seg:
    """A straight line in a rotated frame: offset along the normal, interval [t0, t1] along the direction."""
    off: float
    t0: float
    t1: float
    width: float = 0.0
    lum: float = 0.0  # pen colour lightness, 0 = black, 1 = white


@dataclass
class Wall:
    angle: float  # degrees, [0, 180)
    off: float
    t0: float
    t1: float
    thickness: float  # px
    tag: str = ""
    classification_id: str | None = None
    meta: dict = field(default_factory=dict)

    def endpoints(self) -> tuple[tuple[float, float], tuple[float, float]]:
        a = math.radians(self.angle)
        u, n = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))
        p = lambda t: (u[0] * t + n[0] * self.off, u[1] * t + n[1] * self.off)  # noqa: E731
        return p(self.t0), p(self.t1)


# ------------------------------------------------------------------ extraction

def _is_light(rgb) -> bool:
    """Grey/light pen: CAD uses it for hatching, existing work and background, not new walls."""
    return bool(rgb) and min(rgb) > 0.5


def _lum(rgb) -> float:
    return round(sum(rgb) / len(rgb), 3) if rgb else 0.0


def _clip_segment(x1: float, y1: float, x2: float, y2: float, clip) -> tuple[float, float, float, float] | None:
    """Liang-Barsky: the part of the segment inside `clip` (anything with x0, y0, x1, y1), or None."""
    dx, dy = x2 - x1, y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x1 - clip.x0), (dx, clip.x1 - x1), (-dy, y1 - clip.y0), (dy, clip.y1 - y1)):
        if p == 0:
            if q < 0:
                return None
            continue
        r = q / p
        if p < 0:
            if r > t1:
                return None
            if r > t0:
                t0 = r
        else:
            if r < t0:
                return None
            if r < t1:
                t1 = r
    return (x1 + t0 * dx, y1 + t0 * dy, x1 + t1 * dx, y1 + t1 * dy)


def extract_lines(page: fitz.Page, scale: float, clip: fitz.Rect | None = None,
                  min_stroke_pt: float = 0.0, skip_light: bool = False, min_fill_px: float = 0.0):
    """Straight lines and thin filled rectangles from the page, in image px (visible orientation).

    - Stroked paths give their line segments.
    - Filled-only paths give their edges only when the shape is big (>= min_fill_px on its long
      side). Solid-filled wall shapes qualify; text glyphs and symbols (small filled shapes) don't.
    - min_stroke_pt keeps only lines drawn with at least this pen width.
    Returns (lines, filled_rects): lines = [(x1, y1, x2, y2, width_pt, pen_lightness)]."""
    m = (page.rotation_matrix if page.rotation else fitz.Identity) * fitz.Matrix(scale, scale)
    lines, rects = [], []
    for d in page.get_drawings():
        w = d.get("width") or 0
        stroked = d["type"] in ("s", "fs") and w >= min_stroke_pt and not (skip_light and _is_light(d.get("color")))
        filled = d["type"] in ("f", "fs") and not (skip_light and _is_light(d.get("fill")))
        big_fill = False
        if filled and not stroked and d.get("rect") is not None:
            r = d["rect"] * m
            big_fill = max(r.width, r.height) >= min_fill_px
        for it in d["items"]:
            kind = it[0]
            if kind == "l" and (stroked or big_fill):
                a, b = it[1] * m, it[2] * m
                lines.append((a.x, a.y, b.x, b.y, w, _lum(d.get("color") if stroked else d.get("fill"))))
            elif kind in ("re", "qu"):
                q = (it[1].quad if kind == "re" else it[1]) * m
                corners = [q.ul, q.ur, q.lr, q.ll]
                if stroked:
                    for i in range(4):
                        a, b = corners[i], corners[(i + 1) % 4]
                        lines.append((a.x, a.y, b.x, b.y, w, _lum(d.get("color"))))
                if filled:
                    rects.append(q)
    if clip is not None:
        # Clip lines to the box instead of dropping any line with an end outside it: a wall that
        # crosses the user's selection box used to vanish.
        clipped = []
        for ln in lines:
            c = _clip_segment(ln[0], ln[1], ln[2], ln[3], clip)
            if c is None or math.hypot(c[2] - c[0], c[3] - c[1]) <= 0:
                continue
            clipped.append((c[0], c[1], c[2], c[3], *ln[4:]))  # keep pen width and lightness
        lines = clipped
        # A wall is a thin rectangle too; keep any that still overlaps the box. (Quads have no
        # x0/x1 of their own, so test their bounding rect.)
        rects = [q for q in rects if not (q.rect.x1 < clip.x0 or q.rect.x0 > clip.x1
                                          or q.rect.y1 < clip.y0 or q.rect.y0 > clip.y1)]
    return lines, rects


def _bucket(angle: float) -> int:
    return int(round(angle / ANGLE_BUCKET_DEG)) % int(180 / ANGLE_BUCKET_DEG)


def _angle(x1, y1, x2, y2) -> float:
    return math.degrees(math.atan2(y2 - y1, x2 - x1)) % 180.0


def _to_seg(x1, y1, x2, y2, angle, width=0.0) -> Seg:
    a = math.radians(angle)
    u, n = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))
    ta, tb = x1 * u[0] + y1 * u[1], x2 * u[0] + y2 * u[1]
    off = ((x1 + x2) / 2) * n[0] + ((y1 + y2) / 2) * n[1]
    return Seg(off, min(ta, tb), max(ta, tb), width)


# ------------------------------------------------------------------ interval helpers

def _subtract(iv: tuple[float, float], used: list[tuple[float, float]]) -> list[tuple[float, float]]:
    pieces = [iv]
    for u0, u1 in used:
        nxt = []
        for a, b in pieces:
            if u1 <= a or u0 >= b:
                nxt.append((a, b))
                continue
            if u0 > a:
                nxt.append((a, u0))
            if u1 < b:
                nxt.append((u1, b))
        pieces = nxt
    return pieces


# ------------------------------------------------------------------ core

def pair_walls(lines, rects, ppf: float, min_thk_in=2.5, max_thk_in=14.0, min_len_ft=1.5) -> tuple[list[Wall], dict]:
    min_thk, max_thk = ppf * min_thk_in / 12, ppf * max_thk_in / 12
    min_len = ppf * min_len_ft
    stats = {"lines": len(lines), "filled_rects": len(rects)}

    # Group lines by angle bucket. Lines shorter than the min wall length can't form a wall.
    buckets: dict[int, list[Seg]] = {}
    for x1, y1, x2, y2, w, *rest in lines:
        if math.hypot(x2 - x1, y2 - y1) < min_len * 0.5:
            continue
        ang = _angle(x1, y1, x2, y2)
        b = _bucket(ang)
        canon = b * ANGLE_BUCKET_DEG
        seg = _to_seg(x1, y1, x2, y2, canon, w)
        seg.lum = rest[0] if rest else 0.0
        buckets.setdefault(b, []).append(seg)

    walls: list[Wall] = []
    nb = int(180 / ANGLE_BUCKET_DEG)
    done = set()
    for b in sorted(buckets):
        if b in done:
            continue
        # Merge neighbouring buckets within the angle tolerance into one group.
        group_b = [x for x in range(b, b + int(ANGLE_TOL_DEG / ANGLE_BUCKET_DEG) + 1)
                   if x % nb in buckets and x % nb not in done]
        angle = b * ANGLE_BUCKET_DEG
        segs: list[Seg] = []
        for gb in group_b:
            done.add(gb % nb)
            for s in buckets[gb % nb]:
                if gb != b:  # re-project into this group's frame
                    a0 = math.radians(gb * ANGLE_BUCKET_DEG)
                    u0, n0 = (math.cos(a0), math.sin(a0)), (-math.sin(a0), math.cos(a0))
                    p1 = (u0[0] * s.t0 + n0[0] * s.off, u0[1] * s.t0 + n0[1] * s.off)
                    p2 = (u0[0] * s.t1 + n0[0] * s.off, u0[1] * s.t1 + n0[1] * s.off)
                    lum = s.lum
                    s = _to_seg(*p1, *p2, angle, s.width)
                    s.lum = lum
                segs.append(s)
        segs = drop_dashed(segs, ppf, stats, angle)
        segs.sort(key=lambda s: s.off)

        cands = []
        for i, a in enumerate(segs):
            for j in range(i + 1, len(segs)):
                bseg = segs[j]
                d = bseg.off - a.off
                if d > max_thk:
                    break
                if d < min_thk:
                    continue
                o0, o1 = max(a.t0, bseg.t0), min(a.t1, bseg.t1)
                if o1 - o0 >= min_len:
                    cands.append((d, i, j, o0, o1))
        # Longest shared run first: a real wall's two faces run together for a long way, while a
        # tag box or door frame that happens to sit near one face only overlaps briefly.
        cands.sort(key=lambda c: (-(c[4] - c[3]), c[0]))

        used: dict[int, list[tuple[float, float]]] = {}
        for d, i, j, o0, o1 in cands:
            free = _subtract((o0, o1), used.get(i, []))
            free = [p for f in free for p in _subtract(f, used.get(j, []))]
            for p0, p1 in free:
                if p1 - p0 < min_len:
                    continue
                walls.append(Wall(angle, (segs[i].off + segs[j].off) / 2, p0, p1, d,
                                  meta={"stroke": round((segs[i].width + segs[j].width) / 2, 3),
                                        "lum": max(segs[i].lum, segs[j].lum)}))
                used.setdefault(i, []).append((p0, p1))
                used.setdefault(j, []).append((p0, p1))

    # Thin filled rectangles are walls too (some CAD exports fill walls instead of outlining them).
    for q in rects:
        e1 = math.hypot(q.ur.x - q.ul.x, q.ur.y - q.ul.y)
        e2 = math.hypot(q.ll.x - q.ul.x, q.ll.y - q.ul.y)
        long_, short = max(e1, e2), min(e1, e2)
        if not (min_thk <= short <= max_thk and long_ >= min_len):
            continue
        if e1 >= e2:
            a, bpt = (q.ul + q.ll) / 2, (q.ur + q.lr) / 2
        else:
            a, bpt = (q.ul + q.ur) / 2, (q.ll + q.lr) / 2
        ang = _bucket(_angle(a.x, a.y, bpt.x, bpt.y)) * ANGLE_BUCKET_DEG
        s = _to_seg(a.x, a.y, bpt.x, bpt.y, ang)
        walls.append(Wall(ang, s.off, s.t0, s.t1, short, meta={"filled": True}))

    stats["pairs"] = len(walls)
    return clean_walls(walls, ppf, max_thk, min_len, stats), stats


def clean_walls(walls: list[Wall], ppf: float, max_thk: float, min_len: float, stats: dict) -> list[Wall]:
    """Shared cleanup for vector and raster candidates: dedupe, merge, drop stairs, snap, drop strays."""
    walls = _dedupe(walls)
    walls = merge_collinear(walls, gap=max_thk + ppf / 12)
    walls = drop_ladders(walls, max_thk, ppf, stats)
    snap_junctions(walls, max_thk)
    walls = [w for w in walls if w.t1 - w.t0 >= min_len]
    kept = drop_isolated(walls, ppf)
    kept_ids = {id(w) for w in kept}
    isolated = [w for w in walls if id(w) not in kept_ids]
    # Removed candidates stay reviewable: to_result moves them to result["rejected"].
    stats.setdefault("rejected", []).extend((w, "isolated") for w in isolated)
    stats["isolated_removed"] = len(isolated)
    walls = kept
    stats["walls"] = len(walls)
    confirm_openings(walls)
    # Proof counters the viewer and the proof panel can show.
    stats["spans_opening"] = sum(1 for w in walls if w.meta.get("spans_opening"))
    stats["bridged_walls_lf"] = round(sum(w.t1 - w.t0 for w in walls if w.meta.get("spans_opening")) / ppf, 1)
    return walls


def confirm_openings(walls: list[Wall]) -> None:
    """A wall's faces also break where another wall meets it (a T or a cross); merging bridges that
    too. Such a gap is not an opening. Keep `spans_opening` only for gaps no crossing wall fills."""
    for w in walls:
        gaps = w.meta.get("gaps")
        if not gaps:
            continue
        real = []
        for g0, g1 in gaps:
            mid_t = (g0 + g1) / 2
            a = math.radians(w.angle)
            mx = math.cos(a) * mid_t - math.sin(a) * w.off
            my = math.sin(a) * mid_t + math.cos(a) * w.off
            filled = False
            for o in walls:
                if o is w or abs((o.angle - w.angle + 90) % 180 - 90) < 20:
                    continue  # itself, or (nearly) parallel
                t, d = _closest_t(o, mx, my)
                if o.t0 - w.thickness <= t <= o.t1 + w.thickness and abs(d) <= o.thickness / 2 + (g1 - g0) / 2 + 1:
                    filled = True
                    break
            if not filled:
                real.append((g0, g1))
        w.meta["gaps"] = real
        w.meta["spans_opening"] = bool(real)
        w.meta["bridged_count"] = len(real)
        w.meta["bridged_gap_px"] = max((g1 - g0 for g0, g1 in real), default=0.0)


def drop_dashed(segs: list[Seg], ppf: float, stats: dict | None = None, angle: float = 0.0) -> list[Seg]:
    """CAD draws dashed lines (lot lines, hidden/existing work, fences) as many short collinear
    pieces. A run of 4+ short pieces with a *regular* dash pattern is a dashed line, not a wall.

    Bins are sized from the scale, not from a pixel constant: two faces of one wall are 2.5" apart
    at minimum, so a bin must be narrower than that or separate walls end up in the same row.
    """
    max_dash, max_gap = ppf * DASH_MAX_LEN_FT, ppf * DASH_MAX_GAP_FT
    bin_w = max(1.0, ppf * 2.5 / 12 * DASH_BIN_FRACTION)
    rows: dict[int, list[int]] = {}
    for i, s in enumerate(segs):
        rows.setdefault(round(s.off / bin_w), []).append(i)

    drop: set[int] = set()
    runs: list[list[int]] = []

    def close(run: list[int]) -> None:
        if len(run) < DASH_MIN_RUN:
            return
        gaps = [segs[b].t0 - segs[a].t1 for a, b in zip(run, run[1:])]
        lens = [segs[i].t1 - segs[i].t0 for i in run]
        med_gap, med_len = statistics.median(gaps), statistics.median(lens)
        if med_gap <= 0 or med_len <= 0:
            return
        # One dash pattern throughout: every gap and dash within +-35% of its median.
        # (Was `max(gaps) - min(gaps) <= max(ppf*0.75, 0.5*max(gaps))`, which almost always passed.)
        if max(gaps) > 1.35 * med_gap or max(lens) > 1.35 * med_len:
            return
        drop.update(run)
        runs.append(run)

    for idx in rows.values():
        if len(idx) < DASH_MIN_RUN:
            continue
        idx.sort(key=lambda i: segs[i].t0)
        run = [idx[0]]
        for a, b in zip(idx, idx[1:]):
            gap = segs[b].t0 - segs[a].t1
            short = (segs[b].t1 - segs[b].t0) <= max_dash and (segs[a].t1 - segs[a].t0) <= max_dash
            if short and 0 < gap <= max_gap:
                run.append(b)
            else:
                close(run)
                run = [b]
        close(run)

    if stats is not None:
        # Called once per angle group, so add up. A dashed RATED/HIDDEN wall is real quantity: the
        # reviewer must be able to see how much was thrown away.
        stats["dash_segments_removed"] = stats.get("dash_segments_removed", 0) + len(drop)
        stats["dash_removed_lf"] = round(stats.get("dash_removed_lf", 0.0)
                                         + sum(segs[i].t1 - segs[i].t0 for i in drop) / ppf, 1)
        # One dashed line per run (a single face, so no thickness), for the reviewer to add back.
        stats.setdefault("rejected", []).extend(
            (Wall(angle, segs[r[0]].off, segs[r[0]].t0, segs[r[-1]].t1, 0.0), "dashed") for r in runs)
    return [s for i, s in enumerate(segs) if i not in drop]


def _dedupe(walls: list[Wall]) -> list[Wall]:
    """A filled wall that is also outlined is found twice; keep one."""
    out: list[Wall] = []
    for w in sorted(walls, key=lambda w: -(w.t1 - w.t0)):
        dup = any(
            abs(o.angle - w.angle) < ANGLE_TOL_DEG and abs(o.off - w.off) < max(o.thickness, w.thickness) / 2
            and min(o.t1, w.t1) - max(o.t0, w.t0) > 0.8 * (w.t1 - w.t0)
            for o in out
        )
        if not dup:
            out.append(w)
    return out


def merge_collinear(walls: list[Wall], gap: float) -> list[Wall]:
    """Join pieces of the same wall split at T joints or by broken lines.

    When the two pieces did not overlap, the merge closes a real gap and the wall now runs through
    it (a door, a slot, a chase). That is recorded (`spans_opening`, `bridged_gap_px`,
    `bridged_count`) so the UI can warn, because "Deduct from" on that opening would double-count.
    """
    by_angle: dict[float, list[Wall]] = {}
    for w in walls:
        by_angle.setdefault(w.angle, []).append(w)

    def note_bridge(a: Wall, b: Wall) -> None:
        if b.t0 > a.t1:
            g0, g1 = a.t1, b.t0
        elif b.t1 < a.t0:
            g0, g1 = b.t1, a.t0
        else:
            return  # they overlap: no opening was bridged
        # Remember where; confirm_openings() later drops gaps that are just a crossing wall.
        a.meta.setdefault("gaps", []).append((g0, g1))
        a.meta["spans_opening"] = True
        a.meta["bridged_count"] = a.meta.get("bridged_count", 0) + 1
        a.meta["bridged_gap_px"] = max(a.meta.get("bridged_gap_px", 0.0), g1 - g0)

    out: list[Wall] = []
    for ws in by_angle.values():
        merged: list[Wall] = []
        for w in sorted(ws, key=lambda w: w.off):
            for m in merged:
                tol = max(m.thickness, w.thickness) / 3
                if (abs(m.off - w.off) <= tol and abs(m.thickness - w.thickness) <= tol * 1.5
                        and w.t0 <= m.t1 + gap and w.t1 >= m.t0 - gap):
                    note_bridge(m, w)
                    m.t0, m.t1 = min(m.t0, w.t0), max(m.t1, w.t1)
                    m.meta["merged"] = m.meta.get("merged", 0) + 1
                    break
            else:
                merged.append(Wall(w.angle, w.off, w.t0, w.t1, w.thickness, meta=dict(w.meta)))

        # One more pass: merging can make neighbours touch.
        changed = True
        while changed:
            changed = False
            merged.sort(key=lambda w: (w.off, w.t0))
            for i in range(len(merged) - 1):
                a, b = merged[i], merged[i + 1]
                tol = max(a.thickness, b.thickness) / 3
                # Check overlap both ways: with offsets a pixel apart, b can sit before a along the wall.
                if abs(a.off - b.off) <= tol and b.t0 <= a.t1 + gap and b.t1 >= a.t0 - gap:
                    note_bridge(a, b)
                    a.t0, a.t1 = min(a.t0, b.t0), max(a.t1, b.t1)
                    a.meta["merged"] = a.meta.get("merged", 0) + b.meta.get("merged", 0) + 1
                    if b.meta.get("spans_opening"):
                        a.meta.setdefault("gaps", []).extend(b.meta.get("gaps", []))
                        a.meta["spans_opening"] = True
                        a.meta["bridged_count"] = a.meta.get("bridged_count", 0) + b.meta.get("bridged_count", 0)
                        a.meta["bridged_gap_px"] = max(a.meta.get("bridged_gap_px", 0.0),
                                                       b.meta.get("bridged_gap_px", 0.0))
                    merged.pop(i + 1)
                    changed = True
                    break
        out.extend(merged)
    return out


def drop_ladders(walls: list[Wall], max_thk: float, ppf: float,
                 stats: dict | None = None) -> list[Wall]:
    """Stairs and hatching make rows of short, similar, closely stacked 'walls'. Remove runs of 4+.

    The old rule (members up to 12 ft, neighbours up to ~31" apart) also swallowed real partitions
    in rows (closet banks, chases, furring), which is silent quantity loss. Neighbours now also have
    to step by at most LADDER_MAX_STEP_PER_THICKNESS x their own thickness.
    Neighbours in a run: same angle, next offset within ~2 wall thicknesses, similar length, and
    their spans mostly overlap (hatching along a slanted edge shifts a little each line).
    """
    remove: set[int] = set()
    max_member = ppf * LADDER_MAX_MEMBER_FT
    by_angle: dict[float, list[int]] = {}
    for i, w in enumerate(walls):
        if w.t1 - w.t0 <= max_member:
            by_angle.setdefault(w.angle, []).append(i)

    for members in by_angle.values():
        members.sort(key=lambda i: walls[i].off)
        used: set[int] = set()
        for start in members:
            if start in used:
                continue
            run, cur = [start], start
            for j in members:
                if j in used or j == cur or walls[j].off <= walls[cur].off:
                    continue
                a, b = walls[cur], walls[j]
                step = b.off - a.off
                if step > LADDER_MAX_SPACING_FACTOR * max_thk:
                    break
                if step > LADDER_MAX_STEP_PER_THICKNESS * max(a.thickness, b.thickness):
                    continue  # too far apart for their thickness: partitions in a row, not a ladder
                la, lb = a.t1 - a.t0, b.t1 - b.t0
                overlap = min(a.t1, b.t1) - max(a.t0, b.t0)
                if abs(la - lb) <= 0.35 * max(la, lb) and overlap >= 0.5 * min(la, lb):
                    run.append(j)
                    cur = j
            if len(run) >= LADDER_MIN_RUN:
                remove.update(run)
                used.update(run)

    if stats is not None:
        stats["ladder_removed"] = len(remove)
        stats["ladder_removed_lf"] = round(sum(walls[i].t1 - walls[i].t0 for i in remove) / ppf, 1)
        stats.setdefault("rejected", []).extend((walls[i], "ladder") for i in sorted(remove))
    return [w for i, w in enumerate(walls) if i not in remove]


def drop_isolated(walls: list[Wall], ppf: float) -> list[Wall]:
    """Short pieces that touch no other wall are usually symbols, fixtures or detail linework."""
    def touches(w: Wall, o: Wall) -> bool:
        reach = max(w.thickness, o.thickness) * 1.5
        for p in w.endpoints():
            t, d = _closest_t(o, *p)
            if abs(d) <= reach and o.t0 - reach <= t <= o.t1 + reach:
                return True
        return False

    keep = []
    for w in walls:
        if w.t1 - w.t0 >= ppf * 4 or any(o is not w and touches(w, o) for o in walls):
            keep.append(w)
    return keep


def _closest_t(w: Wall, x: float, y: float) -> tuple[float, float]:
    a = math.radians(w.angle)
    u, n = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))
    return x * u[0] + y * u[1], x * n[0] + y * n[1] - w.off


def snap_junctions(walls: list[Wall], max_thk: float) -> None:
    """Move wall ends onto the centerline of the wall they run into (corners and T joints)."""
    for w in walls:
        for end in ("t0", "t1"):
            p = w.endpoints()[0 if end == "t0" else 1]
            best = None
            for o in walls:
                if o is w:
                    continue
                diff = abs((o.angle - w.angle + 90) % 180 - 90)
                if diff < 20:  # nearly parallel: not a junction
                    continue
                t, d = _closest_t(o, *p)
                reach = o.thickness / 2 + w.thickness
                if abs(d) <= max(reach, max_thk) and o.t0 - reach <= t <= o.t1 + reach:
                    if best is None or abs(d) < abs(best[1]):
                        best = (o, d)
            if best is None:
                continue
            o, _ = best
            # Intersect w's centerline with o's centerline.
            a1, a2 = math.radians(w.angle), math.radians(o.angle)
            u1, n1 = (math.cos(a1), math.sin(a1)), (-math.sin(a1), math.cos(a1))
            n2 = (-math.sin(a2), math.cos(a2))
            # point = u1*t + n1*w.off ; need point·n2 = o.off
            denom = u1[0] * n2[0] + u1[1] * n2[1]
            if abs(denom) < 1e-6:
                continue
            t = (o.off - w.off * (n1[0] * n2[0] + n1[1] * n2[1])) / denom
            if end == "t0" and t < w.t1:
                w.t0 = t
            elif end == "t1" and t > w.t0:
                w.t1 = t


# ------------------------------------------------------------------ tags

def _tag_key(text: str) -> str:
    return text.strip().strip("()<>[]").lower()


def _assign_nearest_first(pairs: list[tuple[float, int, int]],
                          words: list[tuple[float, float, str]]) -> list[tuple[int, int]]:
    """Global greedy matching: shortest (distance, tag, wall) first while both are still free.
    No tag is dropped just because its nearest wall already took another tag. Ties are broken by
    the word itself (text, then position), never by where it sits in the PDF's word list, so the
    result does not depend on that order."""
    used_words: set[int] = set()
    tagged: set[int] = set()
    out = []
    order = sorted(pairs, key=lambda p: (round(p[0], 6), words[p[1]][2], words[p[1]][0], words[p[1]][1], p[2]))
    for _d, wi, k in order:
        if wi in used_words or k in tagged:
            continue
        used_words.add(wi)
        tagged.add(k)
        out.append((wi, k))
    return out


def attach_tags(walls: list[Wall], words: list[tuple[float, float, str]],
                tag_map: dict[str, str], ppf: float) -> int:
    """words: [(x, y, text)] in image px. tag_map: lowercase tag -> classification id.
    Each tag goes to the nearest wall without a tag yet, nearest pair first."""
    reach = ppf * 6  # tags sit within ~6 ft of their wall
    pairs: list[tuple[float, int, int]] = []
    for wi, (x, y, text) in enumerate(words):
        if _tag_key(text) not in tag_map:
            continue
        for k, w in enumerate(walls):
            t, d = _closest_t(w, x, y)
            dist = math.hypot(max(w.t0 - t, 0.0, t - w.t1), d)
            if dist < reach:
                pairs.append((dist, wi, k))
    matched = _assign_nearest_first(pairs, words)
    for wi, k in matched:
        x, y, text = words[wi]
        walls[k].tag, walls[k].classification_id = text.strip(), tag_map[_tag_key(text)]
        walls[k].meta["tag_at"] = [round(x, 1), round(y, 1)]  # proof: where the tag text sits
    return len(matched)


def tag_result_walls(walls: list[dict], words: list[tuple[float, float, str]],
                     tag_map: dict[str, str], ppf: float) -> int:
    """Same as attach_tags, for walls already turned into result dicts (scanned sheets + OCR words)."""
    reach = ppf * 6
    pairs: list[tuple[float, int, int]] = []
    for wi, (x, y, text) in enumerate(words):
        if _tag_key(text) not in tag_map:
            continue
        for k, w in enumerate(walls):
            d, clamped = _point_segment(x, y, *w["points"][0], *w["points"][1], with_clamp=True)
            # A tag labels the middle of a wall, not the end of one that happens to stop nearby.
            d += ppf if clamped else 0.0
            if d < reach:
                pairs.append((d, wi, k))
    matched = _assign_nearest_first(pairs, words)
    for wi, k in matched:
        x, y, text = words[wi]
        walls[k]["tag"], walls[k]["classification_id"] = text.strip(), tag_map[_tag_key(text)]
        walls[k]["tag_at"] = [round(x, 1), round(y, 1)]
    return len(matched)


def _point_segment(px, py, ax, ay, bx, by, with_clamp: bool = False):
    """Distance from a point to a segment: project onto the segment, clamp to its ends.
    With with_clamp, also says whether the foot of the perpendicular fell outside the segment."""
    vx, vy = bx - ax, by - ay
    L2 = vx * vx + vy * vy
    t_raw = 0.0 if L2 == 0 else ((px - ax) * vx + (py - ay) * vy) / L2
    t = max(0.0, min(1.0, t_raw))
    d = math.hypot(px - (ax + t * vx), py - (ay + t * vy))
    return (d, t != t_raw) if with_clamp else d


def page_words(page: fitz.Page, scale: float) -> list[tuple[float, float, str]]:
    m = (page.rotation_matrix if page.rotation else fitz.Identity) * fitz.Matrix(scale, scale)
    out = []
    for w in page.get_text("words"):
        r = fitz.Rect(w[:4]) * m
        out.append(((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2, fix_text(w[4])))
    return out


# Scope filters, measured on four real plan sets against estimators' takeoffs: dropping these kept
# 94% of the walls estimators took off while removing ~22% of the false length.
MIN_PEN_PT = 0.2   # hairline pens draw tables, dimensions and hatching, almost never partitions
# Light grey pens draw existing work and background. Not 0.05: many CAD exports draw "black" as a dark
# grey (0.13 seen on a permit set), and 0.05 dropped every wall on such sheets. On the benchmark sets
# walls between 0.05 and 0.35 total 11 LF, so this costs nothing there.
MAX_PEN_LUM = 0.35


def detect(page: fitz.Page, dpi: float, ppf: float, rect_px: list[float] | None = None,
           tag_map: dict[str, str] | None = None, min_stroke_pt: float = 0.0, skip_light: bool = False,
           min_pen_pt: float = MIN_PEN_PT, max_pen_lum: float = MAX_PEN_LUM, **opts) -> dict:
    scale = dpi / 72
    clip = fitz.Rect(*rect_px) if rect_px else None
    lines, rects = extract_lines(page, scale, clip, min_stroke_pt, skip_light, min_fill_px=ppf * 3)
    walls, stats = pair_walls(lines, rects, ppf, **opts)
    # Filled walls have no pen; only judge stroked faces.
    kept = [w for w in walls if w.meta.get("filled") or "stroke" not in w.meta
            or (w.meta["stroke"] >= min_pen_pt and w.meta.get("lum", 0) <= max_pen_lum)]
    stats["scope_filtered"] = len(walls) - len(kept)
    walls = kept
    stats["tagged"] = 0
    if tag_map:
        words, ts = filtered_tag_words(page, scale, tag_map)
        stats.update(ts)
        stats["tagged"] = attach_tags(walls, words, tag_map, ppf)
        walls = scope_by_tags(walls, ppf, stats)
    return to_result(walls, ppf, stats, "vector")


# Scope from the sheet's own tags. Measured with the two-part markup eval (scripts/eval_walls_vs_markups.py)
# on three plan sets with estimator markups: precision 31-41% -> 53-59%, recall kept at 94-97%. Fixed
# thresholds did not carry across projects (a 10 in cut lost 12% recall on one set, a 30 ft cut 23% on
# another before tags were used); learning the drywall thickness from the tagged walls of each sheet did.
SCOPE_THK_TOL_IN = 1.0     # an untagged wall this far from every tagged-wall thickness is not drywall
SCOPE_MIN_SHARE = 0.05     # a thickness counts once tagged walls of it reach this share of tagged LF
SCOPE_MAX_UNTAGGED_FT = 30.0  # longer untagged runs are exterior, property or grid lines
# Enough tags to learn from. Real tagged sheets had 14-72 tagged walls; a sheet that tags only a few walls
# ("all partitions type A unless noted", the demo plan with 3 tags, a key-notes sheet with 4) would teach a
# wrong thickness and lose real walls, so the rule stays off there. A share-of-length minimum was tried and
# dropped: the whole sheet's length includes site, notes and title block lines, so it switched the rule off
# on every real sheet.
SCOPE_MIN_TAGGED = 10


def scope_by_tags(walls: list[Wall], ppf: float, stats: dict) -> list[Wall]:
    """Drop untagged walls that do not look like this sheet's tagged drywall walls. Only when the sheet
    has at least SCOPE_MIN_TAGGED tagged walls: otherwise every wall is kept. Dropped walls go
    to the reviewable rejected list ("thickness_not_like_tagged", "long_untagged")."""
    tagged = [w for w in walls if w.tag]
    lf: Counter = Counter()
    for w in tagged:
        lf[round(w.thickness / ppf * 12 * 2) / 2] += (w.t1 - w.t0) / ppf
    total = sum(lf.values())
    if len(tagged) < SCOPE_MIN_TAGGED:
        return walls
    modes = [t for t, v in lf.items() if v >= SCOPE_MIN_SHARE * total]
    if not modes:
        return walls
    kept, removed = [], []
    for w in walls:
        if w.tag:
            kept.append(w)
            continue
        thk = w.thickness / ppf * 12
        if all(abs(thk - m) > SCOPE_THK_TOL_IN for m in modes):
            removed.append((w, "thickness_not_like_tagged"))
        elif (w.t1 - w.t0) / ppf >= SCOPE_MAX_UNTAGGED_FT:
            removed.append((w, "long_untagged"))
        else:
            kept.append(w)
    stats["tag_scope_removed"] = len(removed)
    stats["tag_scope_removed_lf"] = round(sum((w.t1 - w.t0) / ppf for w, _ in removed), 1)
    stats.setdefault("rejected", []).extend(removed)
    return kept


def filtered_tag_words(page: fitz.Page, scale: float, tag_map: dict[str, str]):
    """Tag words that pass the symbol filter (tag_symbols.py), and stats for the run."""
    words, st = tag_words(page, scale, set(tag_map), _tag_key, fix_text)
    why = ", ".join(f"{k}:{v}" for k, v in sorted(st["dropped"].items()))
    return words, {"tag_candidates": st["candidates"], "tag_dropped": st["candidates"] - st["kept"],
                   "tag_dropped_why": why, "tag_symbol": st["symbol"] or ""}


def to_result(walls: list[Wall], ppf: float, stats: dict, source: str) -> dict:
    """Walls -> JSON stored on the detection run. `source` and `drawn_as` are kept as proof.
    Candidates the cleanup removed go to result["rejected"] with a reason, so a reviewer can add them back."""
    out = [_wall_json(w, ppf, source) for w in walls]
    out.sort(key=lambda w: -w["length_ft"])
    rejected = [{**_wall_json(w, ppf, source), "reason": why} for w, why in stats.pop("rejected", [])]
    stats["source"] = source
    # Counted here, not in clean_walls: the scope filter (hairline / light-grey pens) drops walls after
    # cleanup, so an earlier count overstated the walls the reviewer actually gets.
    stats["walls"] = len(out)
    stats["total_lf"] = round(sum(w["length_ft"] for w in out), 1)
    return {"walls": out, "stats": validate_stats(stats), "rejected": rejected}


def _wall_json(w: Wall, ppf: float, source: str) -> dict:
    (x1, y1), (x2, y2) = w.endpoints()
    return {
        "points": [[round(float(x1), 2), round(float(y1), 2)], [round(float(x2), 2), round(float(y2), 2)]],
        "length_ft": round(float(w.t1 - w.t0) / ppf, 2),
        "thickness_in": round(float(w.thickness) / ppf * 12, 1),
        "tag": w.tag,
        "tag_at": w.meta.get("tag_at"),
        "classification_id": w.classification_id,
        "source": source,
        "drawn_as": "filled" if w.meta.get("filled") else ("two lines" if source == "vector" else "dark band"),
        "stroke_pt": w.meta.get("stroke"),  # pen width of the faces (vector sheets)
        "pen_lum": w.meta.get("lum"),  # 0 black ... 1 white
        # The merge closed a real gap: the wall runs through an opening. Don't also deduct it.
        "spans_opening": bool(w.meta.get("spans_opening")),
        "bridged_gap_in": (round(float(w.meta.get("bridged_gap_px", 0.0)) / ppf * 12, 1)
                           if w.meta.get("spans_opening") else 0.0),
        "merged_pieces": int(w.meta.get("merged", 0)) + 1,
    }
