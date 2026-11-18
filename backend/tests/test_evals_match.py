"""The golden-sheet wall matcher itself: same line + overlap, one-to-one."""
import pytest

from evals.run import match, pair_iou

PPF = 10.0
W = {"points": [[0, 0], [100, 0]]}


def seg(x0, y0, x1, y1):
    return {"points": [[x0, y0], [x1, y1]]}


def test_identical_and_reversed_walls_match_fully():
    assert pair_iou(W, seg(100, 0, 0, 0), PPF) == pytest.approx(1.0)
    assert match([W], [W], PPF) == (1.0, 1.0, 1.0)


def test_half_overlap_parallel_offset_and_cross():
    assert pair_iou(W, seg(50, 0, 150, 0), PPF) == pytest.approx(50 / 150)
    assert pair_iou(W, seg(0, 5, 100, 5), PPF) == pytest.approx(1.0)  # 6" off: same wall
    assert pair_iou(W, seg(0, 20, 100, 20), PPF) == 0  # 2 ft off: another wall
    assert pair_iou(W, seg(50, -50, 50, 50), PPF) == 0  # crossing


def test_one_detection_matches_one_truth_only():
    p, r, _ = match([W, W], [W], PPF)
    assert (p, r) == (0.5, 1.0)
    assert match([], [W], PPF)[:2] == (0.0, 0.0)
