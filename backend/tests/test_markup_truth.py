"""Estimator-markup truth for the two-part eval: legend reading, per-type masks, geometry and type scores.
Synthetic images, no client files."""
import cv2
import numpy as np

from evals import markup_truth as mt

TEAL, TAN, PINK = (140, 198, 199), (208, 162, 139), (255, 141, 141)
PPF = 10.0  # 10 px per foot


def test_parse_row_reads_tag_height_variant_and_total():
    r = mt.parse_row('IWALL TYPE 2a: @ 9\'-3" HT - MR 45.5 FT')
    assert (r["tag"], r["key"], r["height_ft"], r["qty"], r["unit"]) == ("2a", "2a MR", 9.25, 45.5, "LF")
    assert mt.parse_row("WALL TYPE 7: @ 9'-3\" HT 30.8 FT")["key"] == "7"
    assert mt.parse_row("GENERAL NOTE 4: SEE SPECS")["tag"] is None


def test_swatches_found_even_with_quantity_text_touching():
    img = np.full((120, 300, 3), 255, np.uint8)
    for i, c in enumerate((TEAL, TAN, PINK)):
        y = 10 + 30 * i
        cv2.rectangle(img, (250, y), (268, y + 18), c, -1)
        cv2.rectangle(img, (250, y), (268, y + 18), (0, 0, 0), 1)
        cv2.putText(img, "46.0", (200, y + 14), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (40, 40, 240), 1)  # blue, touching
    sw = mt.swatches(img)
    assert len(sw) == 3
    assert all(np.abs(np.array(s["color"]) - np.array(c)).max() < 12 for s, c in zip(sorted(sw, key=lambda s: s["box"][1]), (TEAL, TAN, PINK)))


def test_legend_rows_ignore_notes_left_of_the_label():
    sw = [{"box": [500, 10, 518, 28], "color": TEAL}, {"box": [500, 40, 518, 58], "color": TAN}]
    words = [{"text": "REFUSE CHUTE TYPE 9 NOTE", "box": [20, 12, 150, 26]},
             {"text": "WALL TYPE 4: @ 9'-3\" HT", "box": [200, 12, 380, 26]}, {"text": "46.0 FT", "box": [440, 12, 498, 26]},
             {"text": "WALL TYPE 2a: @ 9'-3\" HT", "box": [200, 42, 380, 56]}, {"text": "80.6 FT", "box": [440, 42, 498, 56]}]
    rows = mt.legend_rows(sw, words)
    assert [(r["key"], r["qty"]) for r in rows] == [("4", 46.0), ("2a", 80.6)]


def _sheet():
    """Truth: a 30 ft teal (type 4) wall and a 20 ft tan (type 2a) wall, drawn as estimator strokes."""
    img = np.full((400, 600, 3), 255, np.uint8)
    cv2.line(img, (50, 100), (350, 100), TEAL, 5)    # type 4, 30 ft
    cv2.line(img, (50, 250), (250, 250), TAN, 5)     # type 2a, 20 ft
    cv2.rectangle(img, (400, 300), (560, 380), TEAL, -1)  # an area fill, not a wall
    return img


def test_type_masks_drop_area_fills_and_split_by_colour():
    rows = [{"tag": "4", "key": "4", "color": TEAL}, {"tag": "2a", "key": "2a", "color": TAN}]
    masks = mt.type_masks(_sheet(), rows, exclude=[])
    assert set(masks) == {"4", "2a"}
    assert masks["4"][340, 480] == 0          # inside the fill
    assert masks["4"][100, 200] == 255 and masks["2a"][250, 150] == 255
    assert masks["2a"][100, 200] == 0


def test_score_geometry_and_types():
    rows = [{"tag": "4", "key": "4", "color": TEAL}, {"tag": "2a", "key": "2a", "color": TAN}]
    masks = mt.type_masks(_sheet(), rows, exclude=[])
    walls = [
        {"points": [[50, 100], [350, 100]], "length_ft": 30.0, "tag": "4"},    # found, typed right
        {"points": [[50, 250], [150, 250]], "length_ft": 10.0, "tag": "4"},    # half of 2a, typed wrong
        {"points": [[50, 350], [250, 350]], "length_ft": 20.0, "tag": None},   # not an estimator wall
    ]
    s = mt.score(walls, masks, PPF)
    g, t = s["geometry"], s["types"]
    assert g["our_lf"] == 60.0 and g["false_lf"] == 20.0 and abs(g["precision_lf"] - 40 / 60) < 0.01
    assert abs(g["truth_lf"] - 50) < 3 and abs(g["recall_lf"] - 0.8) < 0.05  # 2a's other half is missed
    assert t["per_type"]["4"]["right_lf"] > 28 and t["per_type"]["2a"]["right_lf"] == 0
    assert t["coverage"] > 0.95 and abs(t["accuracy"] - 0.75) < 0.05  # 30 of 40 found ft typed right
