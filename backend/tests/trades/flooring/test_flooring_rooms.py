"""Flooring steps 4-6: rooms from vector walls, with their names, numbers and door openings. Synthetic drawings."""

import math

import fitz
import pytest

from app.trades.flooring.rooms import find_rooms

FT = 18.0        # points per foot: a plan at 1/4" = 1'-0"; at 72 dpi a point is a sheet pixel
T = 0.5 * FT     # 6 inch walls


def _line(page, a, b, width=1.0, **kw):
    shape = page.new_shape()
    shape.draw_line(fitz.Point(*a), fitz.Point(*b))
    shape.finish(color=(0, 0, 0), width=width, **kw)
    shape.commit()


def _wall(page, x0, y0, x1, y1):
    """The two faces of a wall along the rectangle's long sides, with its ends capped."""
    if x1 - x0 >= y1 - y0:
        faces = [((x0, y0), (x1, y0)), ((x0, y1), (x1, y1))]
        caps = [((x0, y0), (x0, y1)), ((x1, y0), (x1, y1))]
    else:
        faces = [((x0, y0), (x0, y1)), ((x1, y0), (x1, y1))]
        caps = [((x0, y0), (x1, y0)), ((x0, y1), (x1, y1))]
    for a, b in faces + caps:
        _line(page, a, b)


def _text(page, x, y, text, size=8, turned=False, below=0.0):
    """Centred text, `below` points under (x, y) as the sheet is read. `turned`: the sheet is shown rotated 90."""
    half = fitz.get_text_length(text, fontsize=size) / 2
    if turned:
        page.insert_text((x + below, y + half), text, fontsize=size, rotate=90)
    else:
        page.insert_text((x - half, y + below), text, fontsize=size)


def _plan(rotate=0):
    """Two rooms side by side, 12'x10' and 8'x10' clear, a 3' door with its swing in the wall between them."""
    doc = fitz.open()
    page = doc.new_page(width=800, height=600)
    left, top = 100.0, 100.0
    mid = left + T + 12 * FT                    # left face of the middle wall
    right = mid + T + 8 * FT                    # left face of the right wall
    bottom = top + T + 10 * FT
    _wall(page, left, top, right + T, top + T)
    _wall(page, left, bottom, right + T, bottom + T)
    _wall(page, left, top, left + T, bottom + T)
    _wall(page, right, top, right + T, bottom + T)
    door_top, door = top + T + 3 * FT, 3 * FT
    _wall(page, mid, top, mid + T, door_top)
    _wall(page, mid, door_top + door, mid + T, bottom + T)
    # The swing: hinge on the upper jamb, leaf drawn open to the right, arc down to the lower jamb.
    hinge = (mid + T, door_top)
    _line(page, hinge, (hinge[0] + door, hinge[1]), width=0.5)
    pts = [(hinge[0] + door * math.cos(a), hinge[1] + door * math.sin(a))
           for a in (math.radians(90 * i / 12) for i in range(13))]
    for a, b in zip(pts, pts[1:]):
        _line(page, a, b, width=0.3)
    # Things that are not walls: a dimension line, a dashed pair and a floor tile grid.
    _line(page, (left, top + 50), (right + T, top + 50), width=0.3)
    _line(page, (left + 40, top), (left + 40, bottom), dashes="[3 3] 0")
    _line(page, (left + 46, top), (left + 46, bottom), dashes="[3 3] 0")
    for i in range(1, 8):
        _line(page, (left + T, top + 80 + i * FT), (mid, top + 80 + i * FT), width=0.3)
    turned = bool(rotate)
    for x, y, name, number in ((left + 100, top + 60, "OFFICE", "101"), (mid + 70, top + 130, "STORAGE", "102")):
        _text(page, x, y, name, turned=turned)
        _text(page, x, y, number, turned=turned, below=12)
    _text(page, 600, 100, "MECHANICAL ROOM", turned=turned)  # printed outside any wall
    page.set_rotation(rotate)
    return doc


@pytest.mark.parametrize("rotate", [0, 90])
def test_rooms_names_areas_and_doors(rotate):
    doc = _plan(rotate)
    result = find_rooms(doc[0], 72, FT)
    rooms = {r.name: r for r in result.rooms}
    assert set(rooms) == {"OFFICE", "STORAGE"}
    office, storage = rooms["OFFICE"], rooms["STORAGE"]
    assert (office.number, storage.number) == ("101", "102")
    assert office.area_sf == pytest.approx(120, rel=0.04)
    assert storage.area_sf == pytest.approx(80, rel=0.04)
    assert office.perimeter_lf == pytest.approx(44, rel=0.05)
    for room in (office, storage):
        assert room.door_count == 1
        assert room.door_width_lf == pytest.approx(3.0, abs=0.2)
        assert room.confidence >= 0.65
    bounds = doc[0].rect  # outlines are in the coordinates of the page as it is displayed
    assert all(0 <= x <= bounds.width and 0 <= y <= bounds.height for r in result.rooms for x, y in r.points)


def test_a_printed_area_that_disagrees_lowers_confidence():
    doc = _plan()
    _text(doc[0], 209, 184, "400 SF")  # under OFFICE 101
    office = next(r for r in find_rooms(doc[0], 72, FT).rooms if r.name == "OFFICE")
    assert office.confidence <= 0.35
    assert any("400 SF" in f for f in office.flags)


def test_no_walls_gives_no_rooms_and_says_so():
    doc = fitz.open()
    page = doc.new_page()
    _text(page, 200, 200, "OFFICE")
    result = find_rooms(page, 72, FT)
    assert result.rooms == []
    assert result.unplaced_labels == ["OFFICE"]
    assert any("No walls" in w for w in result.warnings)


def test_no_scale_measures_nothing():
    result = find_rooms(_plan()[0], 72, 0)
    assert result.rooms == [] and "scale" in result.warnings[0]


def _sheet(*rects, width=800, height=600):
    """A page with walls given as rectangles in feet from (100, 100) points."""
    doc = fitz.open()
    page = doc.new_page(width=width, height=height)
    for x0, y0, x1, y1 in rects:
        _wall(page, *_at(x0, y0), *_at(x1, y1))
    return doc


def _at(x, y):
    return 100 + x * FT, 100 + y * FT


def _box(w, h):
    """The four walls around a clear space w by h feet."""
    return [(-0.5, -0.5, w + 0.5, 0), (-0.5, h, w + 0.5, h + 0.5), (-0.5, -0.5, 0, h + 0.5), (w, -0.5, w + 0.5, h + 0.5)]


def _rooms(doc):
    return find_rooms(doc[0], 72, FT).rooms


def test_a_clean_room_is_measured_to_its_wall_faces():
    doc = _sheet(*_box(10, 8))
    _text(doc[0], *_at(5, 4), "OFFICE")
    assert _rooms(doc)[0].area_sf == pytest.approx(80, rel=0.02)


def test_a_small_closet_is_a_room():
    doc = _sheet(*_box(3.5, 2))
    _text(doc[0], *_at(1.75, 1), "CLOSET", size=6)
    [closet] = _rooms(doc)
    assert closet.name == "CLOSET" and closet.area_sf == pytest.approx(7, rel=0.1)


def test_apartment_letters_count_only_with_an_area_under_them():
    doc = _sheet(*_box(12, 10))
    _text(doc[0], *_at(6, 4), "B")
    assert [r.name for r in _rooms(doc)] in ([], [""])
    _text(doc[0], *_at(6, 4), "AREA: 120.00 S.F.", below=11)
    [bedroom] = _rooms(doc)
    assert bedroom.name == "B" and bedroom.confidence >= 0.75


def _two_bays(names):

    # A 3'-4" doorway whose two jambs are not in line, so nothing closes it: one outline, divided there.
    doc = _sheet(*_box(24, 10), (11.5, 0, 12, 3), (12.6, 6.4, 13.1, 10), (11.5, 2.5, 13.1, 3), (12.6, 6.4, 13.1, 6.9))
    for x, name in zip((5, 19), names):
        _text(doc[0], *_at(x, 5), name)
    return [r for r in _rooms(doc) if r.name]


@pytest.mark.parametrize("names", [("OFFICE", "STORAGE"), ("BEDROOM", "LIVING")])
def test_two_names_are_divided_at_a_doorway_with_no_door(names):
    rooms = _two_bays(names)
    assert {r.name for r in rooms} == set(names)
    assert all(r.confidence < 0.65 and any("divided" in f for f in r.flags) for r in rooms)


def test_open_plan_names_are_not_divided():
    assert [r.name for r in _two_bays(("LIVING", "KITCHEN"))] == ["LIVING + KITCHEN"]


def test_an_open_plan_stays_one_floor_area():
    doc = _sheet(*_box(24, 12))
    for x, name, area in ((6, "LIVING", "190 SF"), (18, "KITCHEN", "98 SF")):
        _text(doc[0], *_at(x, 6), name)
        _text(doc[0], *_at(x, 6), area, below=11)
    [room] = _rooms(doc)
    assert room.name == "LIVING + KITCHEN" and room.confidence >= 0.6
    assert any("Open plan" in f for f in room.flags)


def test_outdoor_space_is_not_presented_as_a_floor():
    doc = _sheet(*_box(14, 8))
    _text(doc[0], *_at(7, 4), "TERRACE")
    [terrace] = _rooms(doc)
    assert terrace.confidence <= 0.15 and any("outdoor" in f for f in terrace.flags)


def test_a_crossed_out_shaft_is_left_out():
    doc = _sheet(*_box(10, 8), (10.5, -0.5, 17, 0), (10.5, 8, 17, 8.5), (16.5, -0.5, 17, 8.5))
    _text(doc[0], *_at(5, 4), "OFFICE")
    for a, b in ((_at(10.6, 0.1), _at(16.4, 7.9)), (_at(10.6, 7.9), _at(16.4, 0.1))):
        _line(doc[0], a, b, width=0.3)
    for a, b, c, d in ((17, -0.5, 27.5, 0), (17, 8, 27.5, 8.5), (27, -0.5, 27.5, 8.5)):  # a room beyond the shaft
        _wall(doc[0], *_at(a, b), *_at(c, d))
    _text(doc[0], *_at(22, 4), "STORAGE")
    result = find_rooms(doc[0], 72, FT)
    assert sorted(r.name for r in result.rooms) == ["OFFICE", "STORAGE"]
    assert any("crossed-out" in w for w in result.warnings)


def test_an_entry_door_swung_past_square_is_counted():
    doc = _sheet((-0.5, -0.5, 12.5, 0), (-0.5, 10, 12.5, 10.5), (12, -0.5, 12.5, 10.5), (-0.5, -0.5, 0, 3),
                 (-0.5, 6, 0, 10.5))
    _text(doc[0], *_at(6, 5), "OFFICE")
    hinge = _at(-0.5, 3)
    pts = [(hinge[0] + 3 * FT * math.cos(a), hinge[1] + 3 * FT * math.sin(a))  # from shut, outward, 120 degrees
           for a in (math.radians(90 + i * 7.5) for i in range(17))]
    for a, b in zip(pts, pts[1:]):
        _line(doc[0], a, b, width=0.3)
    _line(doc[0], hinge, pts[-1], width=0.5)
    [office] = _rooms(doc)
    assert office.door_count == 1 and office.door_width_lf == pytest.approx(3.0, abs=0.2)


def test_a_toilet_room_cut_up_by_partitions_is_measured_from_the_walls():
    doc = fitz.open()
    page = doc.new_page(width=800, height=600)
    for x0, y0, x1, y1 in _box(12, 10):  # cut walls in a heavy pen
        for a, b in (((x0, y0), (x1, y0)), ((x0, y1), (x1, y1)), ((x0, y0), (x0, y1)), ((x1, y0), (x1, y1))):
            _line(page, _at(*a), _at(*b), width=1.0)
    for x0, y0, x1, y1 in ((4, 0, 4.25, 10), (0, 4, 4, 4.25)):  # partitions in a light one, around the name
        for a, b in (((x0, y0), (x1, y0)), ((x0, y1), (x1, y1)), ((x0, y0), (x0, y1)), ((x1, y0), (x1, y1))):
            _line(page, _at(*a), _at(*b), width=0.3)
    for i in range(12):  # much fine line work, so the sheet's heavy pen is not the only one read as walls
        _line(page, (60, 320 + 19 * i + i * i), (760, 320 + 19 * i + i * i), width=0.3)
    _text(page, *_at(2, 2), "WC", size=6)
    [room] = _rooms(doc)
    assert room.area_sf == pytest.approx(120, rel=0.05)
    assert any("partitions" in f for f in room.flags)


def test_outlines_that_are_often_wrong_are_not_sure_enough_to_be_ticked():
    from app.trades.flooring.rooms import _doubts

    for name, area, doors in (("ELEVATOR", 60, [3]), ("STAIR A", 200, [3]), ("WOMEN'S WC", 110, [3, 2]),
                              ("OFFICE", 9, []), ("TRASH", 84, [3] * 6)):
        cap, why = _doubts(name, area, 40, doors, [])
        assert cap < 0.45 and why, name
    for name, area, doors in (("OFFICE", 150, [3]), ("CL", 8, [4]), ("ELEVATOR LOBBY", 360, [3, 3]),
                              ("CORRIDOR", 600, [3] * 8)):
        assert _doubts(name, area, 200, doors, []) == (1.0, ""), name


def _glass_front():
    """A 10'x10' office whose front is a fixed glass panel beside an open doorway, with 1' wall returns at the jambs."""
    doc = _sheet((-0.5, -0.5, 10.5, 0), (-0.5, -0.5, 0, 10.5), (10, -0.5, 10.5, 10.5), (-0.5, 10, 1, 10.5),
                 (9, 10, 10.5, 10.5))
    for y in (10.2, 10.3):
        _line(doc[0], _at(1, y), _at(6, y), width=0.25)
    _text(doc[0], *_at(5, 4), "OFFICE")
    return doc


def test_a_glass_front_closes_the_room_and_its_doorway_is_counted():
    [office] = _rooms(_glass_front())
    assert office.area_sf == pytest.approx(101, rel=0.04)  # to the glass, 10.2' from the back wall
    assert office.door_width_lf == pytest.approx(3.0, abs=0.4)


def test_a_leader_line_beside_a_wall_is_not_its_second_face():
    doc = _sheet(*_box(10, 8))
    _text(doc[0], *_at(5, 4), "OFFICE")
    page = doc[0]
    tip, back = _at(0.05, 0.05), _at(0.5, 0.5)
    page.draw_polyline([fitz.Point(*tip), fitz.Point(back[0] + 2, back[1] - 2), fitz.Point(back[0] - 2, back[1] + 2),
                        fitz.Point(*tip)], color=(0, 0, 0), fill=(0, 0, 0), width=0.2)
    _line(page, back, _at(0.9, 0.9))
    _line(page, _at(0.9, 0.9), _at(9.3, 0.9))  # 11" inside the wall face, as a wall has its two faces
    [office] = _rooms(doc)
    assert office.area_sf == pytest.approx(80, rel=0.02)


def test_a_finish_tag_box_takes_nothing_off_the_room():
    doc = _sheet(*_box(10, 8))
    _text(doc[0], *_at(5, 4), "OFFICE")
    doc[0].draw_rect(fitz.Rect(*_at(4, 0.3), *_at(6, 1.0)), color=(0, 0, 0), width=1)
    _text(doc[0], *_at(5, 0.75), "WF-2", size=6)
    [office] = _rooms(doc)
    assert office.area_sf == pytest.approx(80, rel=0.02)


def test_a_grey_poche_wall_closes_a_room():
    doc = _sheet((-0.5, -0.5, 0, 8.5), (10, -0.5, 10.5, 8.5), (-0.5, 8, 10.5, 8.5))
    doc[0].draw_rect(fitz.Rect(*_at(-0.5, -0.5), *_at(10.5, 0)), color=None, fill=(0.5, 0.5, 0.5))
    _text(doc[0], *_at(5, 4), "BREAKROOM")
    [room] = _rooms(doc)
    assert room.name == "BREAKROOM" and room.area_sf == pytest.approx(80, rel=0.03)


def test_dimension_lines_are_not_wall_faces():
    """A dimension line a few inches inside a wall must go; a wall face with hatching ending against it must stay."""
    import numpy as np

    from app.trades.flooring.rooms import _without_dimensions

    tick = lambda x, y: (x - 0.2, y + 0.2, x + 0.2, y - 0.2)
    segs = np.array([
        (0, 1, 10, 1), tick(0, 1), tick(10, 1),        # a whole dimension line, ticked at both ends
        (0, 3, 4, 3), tick(0, 3),                      # one broken by its figure, which sits past the open end
        (0, 6, 10, 6), (0, 6, 0.3, 6.3), (10, 6, 10.3, 6.3),  # a wall face; hatching only starts at its ends
    ], float)
    keep = _without_dimensions(segs, [(5.0, 3.0)])
    assert not keep[0] and not keep[3]
    assert keep[5] and keep[6] and keep[7]


def test_a_lobby_with_many_openings_is_not_doubted():
    from app.trades.flooring.rooms import _doubts

    assert _doubts("LOBBY", 700, 180, [3.0] * 7, [10.0] * 6)[0] == 1.0
    assert _doubts("OFFICE", 200, 60, [3.0] * 7, [])[0] < 0.45


def test_a_room_stops_at_the_window_sill():
    """One heavy line across a room, a foot or two inside its outline, is the sill: the floor stops there."""
    from app.trades.flooring.rooms import _to_sill

    room = [[0, 0], [10, 0], [10, 13.5], [0, 13.5]]
    sill = [(0, 11.9, -5.0, 25.0)]   # a horizontal line at y = 11.9 running on under the partitions
    cut, depth = _to_sill(room, sill)
    assert abs(depth - 1.6) < 0.01 and abs(max(p[1] for p in cut) - 11.9) < 0.1
    assert _to_sill(room, [(0, 11.9, 3.0, 7.0)]) == (room, 0.0)   # a counter part way across is not a sill
    assert _to_sill(room, [(0, 6.0, -5.0, 25.0)]) == (room, 0.0)  # nor is a line through the middle


def test_walls_of_a_plan_drawn_at_an_angle_are_paired():
    """Faces at 24.2 and 24.3 degrees are one wall, though they fall either side of a half-degree step."""
    doc = fitz.open()
    page = doc.new_page(width=800, height=600)

    def turned(x, y, degrees):
        a = math.radians(degrees)
        return 250 + FT * (x * math.cos(a) - y * math.sin(a)), 100 + FT * (x * math.sin(a) + y * math.cos(a))

    w, h, t = 12, 10, 0.5
    for x0, y0, x1, y1 in ((0, 0, w, 0), (w, 0, w, h), (w, h, 0, h), (0, h, 0, 0)):  # the room's own faces
        _line(page, turned(x0, y0, 24.2), turned(x1, y1, 24.2))
    for x0, y0, x1, y1 in ((-t, -t, w + t, -t), (w + t, -t, w + t, h + t), (w + t, h + t, -t, h + t), (-t, h + t, -t, -t)):
        _line(page, turned(x0, y0, 24.3), turned(x1, y1, 24.3))
    _text(page, *turned(6, 5, 24.25), "OFFICE")
    [office] = find_rooms(page, 72, FT).rooms
    assert office.area_sf == pytest.approx(120, rel=0.04)


def test_a_thick_wall_drawn_with_the_cut_pen_is_a_wall():
    """A 16 inch foundation wall is wider than a partition can be, but both its faces carry the cut pen."""
    doc = _sheet((-0.5, -0.5, 10.5, 0), (-0.5, 8, 10.5, 8.5), (10, -0.5, 10.5, 8.5))
    for x in (0, -16 / 12):
        _line(doc[0], _at(x, -0.5), _at(x, 8.5), width=1.0)
    _text(doc[0], *_at(5, 4), "STORAGE")
    [room] = _rooms(doc)
    assert room.area_sf == pytest.approx(80, rel=0.03)


def test_a_short_step_in_a_wall_lets_no_floor_through():
    """A step too short for its two faces to run beside each other is still closed."""
    from app.trades.flooring.rooms import _jogs

    import numpy as np

    walls = np.zeros((100, 100), np.uint8)
    walls[20, 10:31] = walls[30, 40:61] = 255
    step = np.array([(30, 20, 40, 30), (50, 30, 50, 45), (10, 20, 60, 30)], float)  # a step, a stub, a long line
    assert _jogs(step / 10, walls, lambda p: (int(p[0] * 10), int(p[1] * 10))) == [((3.0, 2.0), (4.0, 3.0))]


def test_a_kitchenette_written_kit_ette_shares_the_living_rooms_floor():
    doc = _sheet(*_box(24, 12))
    for x, name, area in ((6, "LIVING / DINING", "230 SF"), (18, "KIT'ETTE", "58 SF")):
        _text(doc[0], *_at(x, 6), name)
        _text(doc[0], *_at(x, 6), area, below=11)
    [room] = _rooms(doc)
    assert room.name == "LIVING / DINING + KIT'ETTE" and room.confidence >= 0.75
    assert room.area_sf == pytest.approx(288, rel=0.02)


def test_a_glass_line_is_not_widened_by_a_deeper_piece_further_along():
    """A long panel is as wide as it is along most of its length, or it would take floor off the rooms beside it."""
    from app.trades.flooring.rooms import _panes

    drawn = [(0, 0.0, 0.0, 10.0), (0, 0.1, 0.0, 10.0), (0, 0.1, 10.0, 13.0), (0, 0.35, 10.0, 13.0)]
    [(_, low, high, start, end)] = _panes(drawn, [], lambda p: True)
    assert (low, high, start, end) == (0.0, 0.1, 0.0, 13.0)


def test_a_dashed_line_held_as_separate_pieces_is_not_a_wall():
    import numpy as np

    from app.trades.flooring.rooms import _dashed

    dashes = [(x, 0.0, x + 1.0 if i % 2 == 0 else x + 0.2, 0.0) for i, x in enumerate((0, 1.3, 1.8, 3.1, 3.6, 4.9))]
    broken_wall = [(0, 5, 4, 5), (7, 5, 9, 5), (12, 5, 20, 5), (23, 5, 24, 5), (27, 5, 30, 5)]  # doorways, not dashes
    assert _dashed(np.array(dashes + broken_wall, float)).tolist() == [True] * 6 + [False] * 5
