"""Marked-up drawings: items land where they were drawn, also on rotated pages; legend shows totals."""
from types import SimpleNamespace as NS

import fitz
import pytest

from app.services.takeoff.markup_pdf import build_markup_pdf

DPI = 150
WALL = NS(id="w", name="A1 partition", kind="linear", color="#dc2626")
CEIL = NS(id="c", name="GWB ceiling", kind="area", color="#2563eb")
DOOR = NS(id="d", name="Door 3070", kind="count", color="#0891b2")
CLASSES = {c.id: c for c in (WALL, CEIL, DOOR)}


def plan(tmp_path, rotation=0):
    doc = fitz.open()
    page = doc.new_page(width=600, height=400)
    page.set_rotation(rotation)
    path = tmp_path / f"plan{rotation}.pdf"
    doc.save(path)
    return str(path)


def item(cid, kind, points, qty, holes=None):
    return NS(classification_id=cid, kind=kind, points=points, quantity=qty, holes=holes or [])


def build(path, items, sheets=None):
    sheets = sheets or [NS(id="s1", file_id="f", page_index=0, dpi=DPI, number="A-101")]
    return fitz.open(stream=build_markup_pdf("Demo job", sheets, {"f": path}, {"s1": items}, CLASSES), filetype="pdf")


@pytest.mark.parametrize("rotation", [0, 90])
def test_wall_is_drawn_where_it_was_measured(tmp_path, rotation):
    # Image px (150, 300) -> (450, 300) at 150 dpi is visible points (72, 144) -> (216, 144).
    out = build(plan(tmp_path, rotation), [item("w", "linear", [[150, 300], [450, 300]], 20.0)])
    page = out[0]
    line = next(d for d in page.get_drawings() if d["color"] and abs(d["color"][0] - 0xdc / 255) < 0.01)
    vis = line["rect"] * page.rotation_matrix
    assert (vis.x0, vis.x1) == (pytest.approx(72, abs=2), pytest.approx(216, abs=2))
    assert vis.y0 == pytest.approx(144, abs=2)


def test_legend_lists_each_condition_total(tmp_path):
    items = [item("w", "linear", [[10, 10], [100, 10]], 12.0), item("w", "linear", [[10, 50], [100, 50]], 8.5),
             item("c", "area", [[200, 200], [400, 200], [400, 400], [200, 400]], 177.8,
                  holes=[[[250, 250], [300, 250], [300, 300], [250, 300]]]),
             item("d", "count", [[500, 500], [520, 500]], 2)]
    text = build(plan(tmp_path), items)[0].get_text()
    assert "Demo job" in text and "A-101" in text
    assert "20.5 LF" in text and "177.8 SF" in text and "2 EA" in text


def test_only_sheets_with_takeoff_and_nothing_raises(tmp_path):
    path = plan(tmp_path)
    s1 = NS(id="s1", file_id="f", page_index=0, dpi=DPI, number="A-101")
    s2 = NS(id="s2", file_id="f", page_index=0, dpi=DPI, number="A-102")
    assert len(build(path, [item("d", "count", [[5, 5]], 1)], [s1, s2])) == 1
    with pytest.raises(ValueError, match="Nothing"):
        build(path, [])


def test_no_scale_is_said_not_zero(tmp_path):
    assert "no scale" in build(plan(tmp_path), [item("w", "linear", [[0, 0], [9, 9]], None)])[0].get_text()


def test_walls_only_leaves_areas_and_counts_off(tmp_path):
    items = [item("w", "linear", [[10, 10], [400, 10]], 31.2),
             item("c", "area", [[200, 200], [400, 200], [400, 400], [200, 400]], 177.8),
             item("d", "count", [[500, 500]], 2)]
    sheets = [NS(id="s1", file_id="f", page_index=0, dpi=DPI, number="A-101")]
    doc = fitz.open(stream=build_markup_pdf("Demo job", sheets, {"f": plan(tmp_path)}, {"s1": items},
                                           CLASSES, walls_only=True), filetype="pdf")
    text = doc[0].get_text()
    assert "31.2 LF" in text
    assert "177.8 SF" not in text and "2 EA" not in text


def test_long_wall_type_label_still_fits_the_legend_row():
    """insert_textbox writes nothing when text overflows: a long name must shrink, then be cut."""
    import fitz

    from app.services.takeoff.markup_pdf import MIN_LABEL_PT, NAME_W, _fit_label

    long = 'Wall A - 5/8" Type X both sides, 3-5/8" stu... @ 10\'-0" HT'
    label, size = _fit_label(long, NAME_W - 2)
    assert label == long and MIN_LABEL_PT <= size < 8.6
    assert fitz.get_text_length(label, fontname="hebo", fontsize=size) <= NAME_W - 2
    huge = "X" * 120 + " @ 10'-0\" HT"
    label, size = _fit_label(huge, NAME_W - 2)
    assert label.endswith("... @ 10'-0\" HT") and size == MIN_LABEL_PT
    assert fitz.get_text_length(label, fontname="hebo", fontsize=size) <= NAME_W - 2
