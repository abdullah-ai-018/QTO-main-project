"""Tag-to-wall tracing on a generated vector page: a two-line wall, a diamond tag and its leader line."""

import fitz

from app.services.detection import tag_walls

DPI, PPF, K = 150, 28.125, 150 / 72


def _page(leader: bool = True, second_wall: bool = False) -> fitz.Page:
    doc = fitz.open()
    page = doc.new_page(width=600, height=400)
    shape = page.new_shape()
    for y in (200, 206.75):  # a 6 inch wall at 3/16" = 1'
        shape.draw_line((100, y), (400, y))
    if second_wall:
        for y in (120, 126.75):
            shape.draw_line((100, y), (400, y))
    for a, b in (((250, 140), (260, 150)), ((260, 150), (250, 160)), ((250, 160), (240, 150)), ((240, 150), (250, 140))):
        shape.draw_line(a, b)
    if leader:
        shape.draw_line((250, 160), (250, 201))
    shape.finish(width=1.0, color=(0, 0, 0))
    shape.commit()
    return page


def _box() -> list[float]:
    return [244 * K, 144 * K, 256 * K, 156 * K]


def test_tag_resolves_to_the_wall_its_leader_touches():
    result = tag_walls.trace_tags(_page(), DPI, PPF, [{"id": "a", "box": _box()}])["a"]
    assert result["method"] == "leader"
    assert not result["ambiguous"]
    assert len(result["boundaries"]) == 2
    ys = sorted(round(y) for face in result["boundaries"] for _, y in face)
    assert ys[0] == round(200 * K) and ys[-1] == round(206.75 * K)  # the two faces of that wall


def test_tag_without_leader_uses_the_nearest_wall_and_asks_for_review():
    result = tag_walls.trace_tags(_page(leader=False), DPI, PPF, [{"id": "a", "box": _box()}])["a"]
    assert result["method"] == "nearest"
    assert result["ambiguous"] and result["confidence"] < 0.5


def test_a_tag_far_from_every_wall_has_no_result():
    far = [2000.0, 50.0, 2020.0, 70.0]
    assert tag_walls.trace_tags(_page(), DPI, PPF, [{"id": "a", "box": far}])["a"] is None


def test_page_with_few_drawings_is_not_a_vector_page():
    assert not tag_walls.is_vector_page(_page())
