"""One outline with two floors is split along the finish line, and only where the line closes an area."""

import fitz
from shapely.geometry import Polygon

from app.trades.flooring.finish_areas import split

DPI, PPF = 72, 10  # a PDF point is a sheet pixel, ten to the foot
ROOM = [[100, 100], [500, 100], [500, 400], [100, 400]]  # 40' x 30'


def page_with(lines):
    document = fitz.open()
    page = document.new_page(width=600, height=500)
    for a, b in lines:
        page.draw_line(a, b, color=(0, 0, 0), width=0.5)
    return document, page


def test_a_closed_finish_line_cuts_its_area_out():
    document, page = page_with([((350, 250), (500, 250)), ((350, 250), (350, 400))])  # 15' x 15' in a corner
    rest, part, line = split(page, DPI, PPF, ROOM, (420, 320))
    assert abs(Polygon(part).area / PPF ** 2 - 225) < 15
    assert abs(Polygon(rest).area / PPF ** 2 - 975) < 30
    assert abs(line - 30) < 2  # only the two drawn sides are a finish line; the other two are walls


def test_an_open_line_splits_nothing():
    document, page = page_with([((350, 250), (500, 250))])
    assert split(page, DPI, PPF, ROOM, (420, 320)) is None
