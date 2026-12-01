"""Markups on a plan: each kind needs its own number of points, notes need text, pictures need an image data URL."""

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.routers.markups import _check
from app.schemas import MarkupIn


def _body(**kw):
    base = {"kind": "pen", "points": [[0, 0], [10, 10]], "color": "#dc2626"}
    base.update(kw)
    return MarkupIn(**base)


def test_each_kind_with_its_points_is_accepted():
    _check(_body())
    _check(_body(kind="highlight", points=[[0, 0], [5, 5]]))
    _check(_body(kind="note", points=[[3, 4]], text="Check this"))
    _check(_body(kind="image", points=[[0, 0], [50, 40]], data="data:image/png;base64,AAAA"))


@pytest.mark.parametrize("kw", [
    {"kind": "pen", "points": [[1, 1]]},                       # a pen line needs two points
    {"kind": "highlight", "points": [[0, 0], [1, 1], [2, 2]]},  # a highlight is a rectangle: two corners
    {"kind": "note", "points": [[0, 0], [1, 1]], "text": "x"},  # a note sits on one point
    {"kind": "image", "points": [[0, 0]], "data": "data:image/png;base64,AA"},
])
def test_wrong_number_of_points_is_refused(kw):
    with pytest.raises(HTTPException) as err:
        _check(_body(**kw))
    assert err.value.status_code == 400


def test_note_needs_text():
    with pytest.raises(HTTPException):
        _check(_body(kind="note", points=[[1, 1]], text="   "))


def test_picture_must_be_an_image_data_url():
    with pytest.raises(HTTPException):
        _check(_body(kind="image", points=[[0, 0], [1, 1]], data="https://example.com/a.png"))


def test_point_must_be_x_and_y():
    with pytest.raises(HTTPException):
        _check(_body(points=[[1, 2, 3], [4, 5]]))


def test_colour_must_be_six_digit_hex():
    with pytest.raises(ValidationError):
        _body(color="red")
