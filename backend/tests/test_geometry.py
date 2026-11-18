"""Takeoff quantities from drawn points: feet, square feet, counts. Sheet at 10 px per foot."""
import pytest

from app.services.takeoff.geometry import (compute_quantity, net_area, polygon_area, polyline_length,
                                           validate_holes, validate_points)

PPF = 10.0
SQUARE = [[0, 0], [100, 0], [100, 100], [0, 100]]  # 10 ft x 10 ft


def test_linear_feet_follow_every_segment():
    assert compute_quantity("linear", [[0, 0], [30, 40], [30, 140]], PPF) == pytest.approx(5 + 10)


def test_area_square_feet_and_count():
    assert compute_quantity("area", SQUARE, PPF) == pytest.approx(100)
    assert compute_quantity("count", [[1, 1], [2, 2], [3, 3]], PPF) == 3


def test_no_scale_gives_no_quantity_except_counts():
    assert compute_quantity("linear", [[0, 0], [10, 0]], None) is None
    assert compute_quantity("area", SQUARE, None) is None
    assert compute_quantity("count", [[0, 0]], None) == 1


def test_overlapping_cutouts_are_taken_off_once():
    holes = [[[10, 10], [50, 10], [50, 50], [10, 50]], [[30, 30], [70, 30], [70, 70], [30, 70]]]
    cut = 40 * 40 * 2 - 20 * 20  # union of two 4x4 ft squares overlapping 2x2 ft
    assert compute_quantity("area", SQUARE, PPF, holes) == pytest.approx((100 * 100 - cut) / PPF ** 2)


def test_cutout_poking_outside_only_removes_the_inside():
    assert net_area(SQUARE, [[[80, 80], [120, 80], [120, 120], [80, 120]]]) == pytest.approx(100 * 100 - 20 * 20)


def test_bowtie_counts_both_lobes():
    bowtie = [[0, 0], [100, 100], [100, 0], [0, 100]]
    assert polygon_area(bowtie) == 0  # the shoelace formula cancels the lobes
    assert net_area(bowtie) == pytest.approx(2 * 2500)


def test_polyline_length_of_one_point_is_zero():
    assert polyline_length([[5, 5]]) == 0


@pytest.mark.parametrize("kind,points,msg", [
    ("linear", [[0, 0]], "at least 2"),
    ("area", [[0, 0], [10, 0], [20, 0]], "no size"),
    ("area", [[0, 0], [100, 100], [100, 0], [0, 100]], "crosses itself"),
    ("linear", [[0, 0], [float("nan"), 1]], "finite"),
])
def test_bad_points_are_refused(kind, points, msg):
    assert msg in validate_points(kind, points)


def test_holes_must_be_inside_and_not_cover_everything():
    assert validate_holes(SQUARE, [[[10, 10], [20, 10], [20, 20], [10, 20]]]) is None
    assert "inside" in validate_holes(SQUARE, [[[200, 200], [210, 200], [210, 210], [200, 210]]])
    assert "whole area" in validate_holes(SQUARE, [SQUARE])
