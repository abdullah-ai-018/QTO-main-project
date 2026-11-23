"""Wall tag symbol filter: grid bubbles, callouts and off-symbol numbers are not wall tags.
Synthetic one-page PDFs drawn with PyMuPDF, no plan files."""
import math

import fitz

from app.services.detection.tag_symbols import tag_words
from app.services.detection.wall_detect import _tag_key, fix_text

FONT = 8


def text(page, x, y, t):
    page.insert_text((x - 2.2 * len(t), y + 2.8), t, fontsize=FONT)


def circle(page, x, y, r=9):
    page.draw_circle((x, y), r, color=(0, 0, 0), width=0.6)


def polyline_circle(page, x, y, r=9, n=24):
    pts = [(x + r * math.cos(2 * math.pi * k / n), y + r * math.sin(2 * math.pi * k / n)) for k in range(n + 1)]
    page.draw_polyline(pts, color=(0, 0, 0), width=0.6)


def diamond(page, x, y, r=10, leader=False):
    page.draw_polyline([(x, y - r), (x + r, y), (x, y + r), (x - r, y), (x, y - r)], color=(0, 0, 0), width=0.6)
    if leader:
        page.draw_line((x, y + r), (x, y + 3 * r), color=(0, 0, 0), width=0.6)


def rect(page, x, y, r=8):
    page.draw_rect(fitz.Rect(x - r, y - r * 0.8, x + r, y + r * 0.8), color=(0, 0, 0), width=0.6)


def run(page, tags):
    words, st = tag_words(page, 1.0, {t.lower() for t in tags}, _tag_key, fix_text)
    return sorted(w[2] for w in words), st


def new_page():
    return fitz.open().new_page(width=600, height=400)


def test_grid_bubble_dropped_plain_tag_kept():
    p = new_page()
    circle(p, 50, 50); text(p, 50, 50, "1")        # grid bubble
    text(p, 200, 200, "1")                          # plain-text wall tag
    polyline_circle(p, 300, 50); text(p, 300, 50, "1")  # bubble drawn as short straight pieces
    kept, st = run(p, ["1"])
    assert kept == ["1"]
    assert st["dropped"] == {"in_circle": 2} and st["symbol"] is None


def test_detail_callout_dropped():
    p = new_page()
    text(p, 100, 100, "2"); text(p, 100, 112, "A-607.00")  # detail number over its sheet reference
    text(p, 300, 300, "2")
    kept, st = run(p, ["2"])
    assert kept == ["2"] and st["dropped"] == {"callout": 1}


def test_symbol_learned_from_lettered_tags():
    p = new_page()
    for i, t in enumerate(["6C", "5C", "2C", "10C"]):   # the sheet's wall tags: diamonds, one with a leader
        x = 60 + 90 * i
        diamond(p, x, 80, leader=(i == 0)); text(p, x, 80, t)
    diamond(p, 100, 250); text(p, 100, 250, "3")       # digits-only tag in the same symbol: kept
    rect(p, 300, 250); text(p, 300, 250, "3")          # a schedule or keynote box: dropped
    text(p, 450, 250, "3")                             # plain text: dropped once the symbol is known
    kept, st = run(p, ["6C", "5C", "2C", "10C", "3"])
    assert st["symbol"] == "diamond"
    assert kept == ["10C", "2C", "3", "5C", "6C"]
    assert st["dropped"] == {"not_in_diamond": 2}


def test_lettered_tags_kept_even_off_symbol():
    p = new_page()
    for i, t in enumerate(["A1", "A2", "A3"]):
        rect(p, 60 + 90 * i, 80); text(p, 60 + 90 * i, 80, t)
    text(p, 400, 200, "A1")  # a lettered tag is unambiguous text: never dropped for its symbol
    kept, st = run(p, ["A1", "A2", "A3"])
    assert st["symbol"] == "rect" and kept.count("A1") == 2
