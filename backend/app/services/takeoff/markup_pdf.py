"""Marked-up drawings: the original plan pages with the takeoff drawn on them, for the bid package.

Items are stored in sheet-image pixels (the page rendered at sheet.dpi, as seen on screen). Pixels map
to visible page points by 72 / dpi, and the page's derotation matrix maps those onto the unrotated page
that PyMuPDF draws on, so rotated sheets come out right.

Wall annotation follows the estimator convention used on real bid markups: each wall type keeps its own
colour; a wall is drawn as a band as wide as the wall itself; the top-left shows one row per type (a
wall-section glyph, the type and its height) beside that type's total with a colour swatch. Ceiling areas
and counted openings keep the lighter treatment.
"""

import fitz

from app.services.takeoff.materials import UNITS, item_parts, second_face

ROW_H = 17          # one line of the type table
PAD = 9
GLYPH_W, NAME_W, QTY_W, SWATCH_W = 15, 214, 66, 11
DEFAULT_THICKNESS_IN = 5.0   # hand-drawn walls have no measured thickness
# A pen weight, not a fill: measured against real bid markups, an estimator's wall stroke reads about
# 2-3 pt on paper and runs along the wall. Covering the wall thickness looked like a paint spill.
MIN_BAND_PT, MAX_BAND_PT = 2.4, 3.2


def _rgb(hex_color: str) -> tuple[float, float, float]:
    h = (hex_color or "#2563eb").lstrip("#")
    try:
        r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
        return r, g, b
    except ValueError:
        return (0.15, 0.39, 0.92)


def _qty(q: float | None, unit: str) -> str:
    return "no scale" if q is None else f"{q:,.0f} {unit}" if unit == "EA" else f"{q:,.1f} {unit}"


def _ft_in(h: float) -> str:
    """9.25 -> 9'-3\""""
    whole, inches = divmod(round(h * 12), 12)
    return f"{whole}'-{inches}\""


MAX_LISTED_HEIGHTS = 3


def _height_text(heights: list[float]) -> str:
    """The heights of a type's walls on this sheet: one, a short list, or the lowest to the highest."""
    texts = list(dict.fromkeys(_ft_in(h) for h in sorted(heights, reverse=True)))
    if len(texts) <= MAX_LISTED_HEIGHTS:
        return " / ".join(texts)
    return f"{texts[-1]} TO {texts[0]}"


def _type_label(c, heights: list[float] | None = None) -> str:
    """'A1 - Wall A @ 10'-0" HT': tag and condition name, with the heights the traced walls really use (a wall split
    into parts lists each height); the wall type's own height only when no wall height is known."""
    tag = (getattr(c, "tag", "") or "").strip()
    name = getattr(c, "name", "") or "Wall type"
    base = f"{tag} - {name}" if tag and not name.startswith(tag) else name
    base = base if len(base) <= 50 else base[:47] + "..."
    used = heights or [h for h in [getattr(c, "height_ft", None)] if h]
    return f"{base} @ {_height_text(used)} HT" if used else base


LABEL_PT, MIN_LABEL_PT = 8.6, 6.4


def _fit_label(label: str, width: float, font: str = "hebo") -> tuple[str, float]:
    """The label at the largest size from LABEL_PT down to MIN_LABEL_PT that fits one legend row.
    insert_textbox writes nothing at all when text does not fit, so a long wall type name used to vanish
    from the legend. Past the smallest size the name is cut (ASCII '...': the base-14 fonts have no
    ellipsis glyph), keeping the height suffix."""
    size = LABEL_PT
    while size >= MIN_LABEL_PT:
        if fitz.get_text_length(label, fontname=font, fontsize=size) <= width:
            return label, size
        size = round(size - 0.4, 1)
    head, sep, tail = label.rpartition(" @ ")
    if not sep:
        head, tail = label, ""
    suffix = f" @ {tail}" if sep else ""
    while head and fitz.get_text_length(head + "..." + suffix, fontname=font, fontsize=MIN_LABEL_PT) > width:
        head = head[:-1]
    return head.rstrip() + "..." + suffix, MIN_LABEL_PT


def _band_width_pt(thickness_in: float | None, ppf: float | None, dpi: float) -> float:
    """The wall's own thickness, in page points, so the colour covers the wall instead of tracing a line."""
    if not thickness_in or not ppf:
        return MIN_BAND_PT
    return max(MIN_BAND_PT, min(thickness_in / 12 * ppf * 72 / dpi, MAX_BAND_PT))


def _wall_thickness_in(item) -> float:
    ev = getattr(item, "evidence", None) or {}
    geo = ev.get("geometry") or {}
    return float(geo.get("thickness_in") or DEFAULT_THICKNESS_IN)


def build_markup_pdf(project_name: str, sheets: list, paths: dict[str, str], items_by_sheet: dict[str, list],
                     classes: dict, walls_only: bool = False) -> bytes:
    """sheets: in order; paths: file id -> PDF path; items_by_sheet: sheet id -> items; classes: id -> class.
    One output page per sheet that has takeoff on it. walls_only drops ceiling areas and counts."""
    out, docs = fitz.open(), {}
    try:
        for s in sheets:
            its = items_by_sheet.get(s.id) or []
            if walls_only:
                its = [i for i in its if i.kind == "linear"]
            if not its:
                continue
            if s.file_id not in docs:
                docs[s.file_id] = fitz.open(paths[s.file_id])
            out.insert_pdf(docs[s.file_id], from_page=s.page_index, to_page=s.page_index)
            page = out[-1]
            M = fitz.Matrix(72 / s.dpi, 72 / s.dpi) * page.derotation_matrix
            pt = lambda p: fitz.Point(p[0], p[1]) * M  # noqa: E731
            totals: dict[str, float | None] = {}
            heights: dict[str, set[float]] = {}
            floor = {s.id: getattr(s, "wall_height_ft", None)}
            ids = {getattr(i, "id", None) for i in its}
            for it in its:
                c = classes.get(it.classification_id)
                if not c or not it.points:
                    continue
                col = _rgb(c.color)
                if it.kind == "linear" and len(it.points) >= 2:
                    _draw_wall(page, it, col, pt, s)
                    heights.setdefault(c.id, set()).update(
                        round(p["height_ft"], 4) for p in item_parts(it, floor, c) if p["height_ft"])
                elif it.kind == "area" and len(it.points) >= 3:
                    sh = page.new_shape()
                    for ring in [it.points, *(it.holes or [])]:
                        sh.draw_polyline([pt(p) for p in ring + ring[:1]])
                    sh.finish(color=col, fill=col, width=1.2, fill_opacity=0.22, stroke_opacity=0.9, even_odd=True)
                    sh.commit()
                elif it.kind == "count":
                    sh = page.new_shape()
                    for p in it.points:
                        sh.draw_circle(pt(p), 5)
                    sh.finish(color=(1, 1, 1), fill=col, width=0.8)
                    sh.commit()
                else:
                    continue
                if second_face(it, ids):  # the other face of a double-traced wall is drawn, its length is not added
                    continue
                prev = totals.get(c.id, 0.0)
                totals[c.id] = None if prev is None or it.quantity is None else prev + it.quantity
            _legend(page, project_name, s, totals, classes, heights)
        if not len(out):
            raise ValueError("Nothing has been measured yet")
        return out.tobytes(garbage=3, deflate=True)
    finally:
        for d in docs.values():
            d.close()
        out.close()


def _draw_wall(page: fitz.Page, it, col, pt, sheet) -> None:
    """One wall as a band of its own thickness, square ends so runs meeting at a corner close cleanly."""
    width = _band_width_pt(_wall_thickness_in(it),
                           getattr(sheet, "pixels_per_foot", None),
                           getattr(sheet, "dpi", 150) or 150)
    sh = page.new_shape()
    if len(it.points) == 2:
        sh.draw_line(pt(it.points[0]), pt(it.points[1]))
    else:  # reshaped / hand-drawn run: one polyline down the middle
        sh.draw_polyline([pt(p) for p in it.points])
    sh.finish(color=col, width=width, stroke_opacity=0.95, closePath=False, lineCap=2, lineJoin=1)
    sh.commit()


def _wall_glyph(page: fitz.Page, x: float, y: float, col, derot) -> None:
    """A tiny wall cross-section, the way an estimator's type key is drawn: filled section with studs."""
    w, h = 11.0, 13.0
    page.draw_rect(fitz.Rect(x, y, x + w, y + h) * derot, color=(0.15, 0.15, 0.15), fill=col, width=0.6)
    for dx in (x + 3.1, x + w - 3.1):
        page.draw_line(fitz.Point(dx, y + 1.8) * derot, fitz.Point(dx, y + h - 1.8) * derot,
                       color=(1, 1, 1), width=0.9)


def _legend(page: fitz.Page, project_name: str, sheet, totals: dict, classes: dict, heights: dict) -> None:
    """Estimator's type table, top-left: glyph + type + height, then that type's total and colour swatch."""
    rows = [(classes[cid], q) for cid, q in totals.items() if cid in classes]
    if not rows:
        return
    rows.sort(key=lambda r: -(r[1] or 0))  # biggest wall type first, like a bid summary
    derot = page.derotation_matrix
    width = PAD * 2 + GLYPH_W + NAME_W + QTY_W + SWATCH_W + 8
    height = PAD * 2 + ROW_H * (len(rows) + 1)
    box = fitz.Rect(26, 26, 26 + width, 26 + height)
    # White card, no frame: the plan's own paper shows it off without boxing it in.
    page.draw_rect(box * derot, color=None, fill=(1, 1, 1), width=0, fill_opacity=0.9)

    head = f"{project_name[:40]}  |  {sheet.number or 'Sheet'}"
    page.insert_textbox(fitz.Rect(box.x0 + PAD, box.y0 + PAD - 2, box.x1 - PAD, box.y0 + PAD + ROW_H) * derot,
                        head, fontsize=9, fontname="hebo", color=(0, 0, 0), rotate=page.rotation)

    y = box.y0 + PAD + ROW_H
    for c, q in rows:
        col = _rgb(c.color)
        _wall_glyph(page, box.x0 + PAD, y + 1, col, derot)

        label, size = _fit_label(_type_label(c, list(heights.get(c.id) or [])), NAME_W - 2)  # textbox keeps a small inner margin
        page.insert_textbox(
            fitz.Rect(box.x0 + PAD + GLYPH_W + 2, y + 1,
                      box.x0 + PAD + GLYPH_W + 2 + NAME_W, y + 1 + ROW_H) * derot,
            label, fontsize=size, fontname="hebo", color=(0, 0, 0), rotate=page.rotation)

        qx = box.x0 + PAD + GLYPH_W + 2 + NAME_W
        page.insert_textbox(
            fitz.Rect(qx, y + 1, qx + QTY_W, y + 1 + ROW_H) * derot,
            _qty(q, UNITS.get(c.kind, "LF")), fontsize=9.2, fontname="hebo", color=col,
            rotate=page.rotation, align=fitz.TEXT_ALIGN_RIGHT)

        sx = qx + QTY_W + 4
        page.draw_rect(fitz.Rect(sx, y + 3, sx + SWATCH_W, y + 3 + SWATCH_W) * derot,
                       color=(0.6, 0.6, 0.6), fill=col, width=0.5)
        y += ROW_H
