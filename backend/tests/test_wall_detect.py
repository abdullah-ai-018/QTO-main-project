"""Unit tests for the geometry fixes in wall_detect (Task 1). Plain tuples, no PDFs needed, except
one test that builds a tiny PDF in memory to check clipping end to end."""
import copy

import fitz
import pytest

from app.services.detection.wall_detect import (
    Wall,
    _clip_segment,
    _to_seg,
    attach_tags,
    clean_walls,
    drop_dashed,
    drop_ladders,
    extract_lines,
    merge_collinear,
    to_result,
)

PPF = 4.6  # ~1/8" = 1'-0" at 150 dpi in the patch's numbers
MAX_THK = 14 / 12 * PPF
MERGE_GAP = MAX_THK + PPF / 12  # what clean_walls uses


class Rect:  # stand-in for fitz.Rect
    def __init__(self, x0, y0, x1, y1):
        self.x0, self.y0, self.x1, self.y1 = x0, y0, x1, y1


def horiz(off, t0, t1, thk=6 / 12 * PPF):
    return Wall(0.0, off, t0, t1, thk)


def inches(v):
    return v / 12 * PPF


# ---- 1. clipping -------------------------------------------------------------
def test_clip_keeps_crossing_line():
    c = _clip_segment(-50, 100, 500, 100, Rect(0, 0, 200, 200))
    assert c is not None
    assert c[0] == pytest.approx(0) and c[2] == pytest.approx(200)
    assert c[1] == c[3] == pytest.approx(100)


def test_clip_returns_none_outside():
    assert _clip_segment(-50, -50, -10, -10, Rect(0, 0, 200, 200)) is None


def test_extract_lines_clips_and_keeps_pen_data():
    """A wall face crossing the selection box is cut to the box, not dropped, and keeps its pen."""
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    page.draw_line((10, 100), (390, 100), width=0.7, color=(0, 0, 0))
    lines, _ = extract_lines(page, 1.0, fitz.Rect(100, 50, 300, 150))
    assert len(lines) == 1
    x1, y1, x2, y2, width, lum = lines[0]
    assert (min(x1, x2), max(x1, x2)) == (pytest.approx(100), pytest.approx(300))
    assert width == pytest.approx(0.7) and lum == 0.0


# ---- 2. dashed lines ---------------------------------------------------------
def test_drop_dashed_is_scale_invariant():
    for ppf in (2.0, 4.6, 25.0):
        segs = [_to_seg(i * 12, 50, i * 12 + 8, 50, 0.0) for i in range(6)]  # 8 on, 4 off
        assert drop_dashed(segs, ppf) == [], f"dash pattern missed at ppf={ppf}"


def test_drop_dashed_keeps_two_real_faces():
    segs = [_to_seg(0, 50, 800, 50, 0.0), _to_seg(0, 66, 800, 66, 0.0)]
    assert len(drop_dashed(segs, PPF)) == 2


def test_drop_dashed_keeps_irregular_pieces():
    """Broken wall pieces with uneven gaps are not a dash pattern."""
    xs = [(0, 8), (11, 19), (30, 38), (40, 48), (60, 68)]  # gaps 3, 11, 2, 12
    segs = [_to_seg(a, 50, b, 50, 0.0) for a, b in xs]
    assert len(drop_dashed(segs, PPF)) == 5


def test_drop_dashed_stats_add_up_across_calls():
    """pair_walls calls this once per angle group; counts must accumulate, not be overwritten."""
    stats: dict = {}
    for _ in range(2):
        drop_dashed([_to_seg(i * 12, 50, i * 12 + 8, 50, 0.0) for i in range(6)], PPF, stats)
    assert stats["dash_segments_removed"] == 12
    assert stats["dash_removed_lf"] == pytest.approx(2 * 6 * 8 / PPF, abs=0.1)


# ---- 3. ladder filter --------------------------------------------------------
def test_ladder_keeps_four_foot_partitions():
    walls = [horiz(100 + i * 12, 0, 4 * PPF) for i in range(4)]  # 4 ft walls, 12 px apart
    assert len(drop_ladders(walls, MAX_THK, PPF)) == 4


def test_ladder_removes_paired_tread_lines():
    """What the detector really makes of a stair: pairs of tread lines, as thick as the going (11")
    and repeating every two goings (22")."""
    walls = [horiz(100 + i * inches(22), 0, inches(48), thk=inches(11)) for i in range(6)]
    assert drop_ladders(walls, MAX_THK, PPF) == []


def test_ladder_keeps_short_partitions_in_a_row():
    """Closet bank: five 5 ft partitions 2 ft apart. The old 12 ft limit deleted these."""
    walls = [horiz(100 + i * inches(24), 0, 5 * PPF) for i in range(5)]
    assert len(drop_ladders(walls, MAX_THK, PPF)) == 5


@pytest.mark.parametrize("width_in", [36, 44, 60])
def test_ladder_removes_stair_treads(width_in):
    # Treads at a real 11" going, as wide as real stairs. (The patch file spaced them 12 px, about
    # 31" at this scale, beyond its own neighbour limit, and its 3 ft member limit would let 44"
    # commercial stairs back in as walls.)
    walls = [horiz(100 + i * inches(11), 0, inches(width_in)) for i in range(6)]
    stats: dict = {}
    assert drop_ladders(walls, MAX_THK, PPF, stats) == []
    assert stats["ladder_removed"] == 6
    assert stats["ladder_removed_lf"] == pytest.approx(6 * width_in / 12, abs=0.1)


# ---- 4. tag assignment -------------------------------------------------------
# Two walls on one line with a 4 ft gap; both tags printed near the end of the first one.
# (The patch file put the second wall ~54 ft away, beyond the 6 ft tag reach, so it could never
# receive a tag.) Old code: A2's nearest wall is already tagged -> A2 dropped.
TAG_WORDS = [(195.0, 100.0, "A1"), (200.0, 100.0, "A2")]


def two_walls():
    return horiz(100, 0, 200), horiz(100, 200 + 4 * PPF, 400)


def test_second_tag_goes_to_next_wall():
    a, b = two_walls()
    words = TAG_WORDS
    n = attach_tags([a, b], words, {"a1": "id1", "a2": "id2"}, PPF)
    assert n == 2
    assert (a.tag, b.tag) == ("A1", "A2")


def test_tags_do_not_depend_on_word_order():
    results = []
    for ws in (TAG_WORDS, list(reversed(TAG_WORDS))):
        a, b = two_walls()
        attach_tags([a, b], ws, {"a1": "id1", "a2": "id2"}, PPF)
        results.append((a.tag, b.tag))
    assert results[0] == results[1]


# ---- 5. opening flag ---------------------------------------------------------
def test_merge_flags_bridged_opening():
    # A real 10" gap. (The patch file used 10 px, about 26" at this scale, which is more than the
    # ~15" merge limit, so those pieces would never merge.)
    gap = inches(10)
    walls = [horiz(100, 0, 200), horiz(100, 200 + gap, 400)]
    merged = merge_collinear(walls, gap=MERGE_GAP)
    assert len(merged) == 1
    assert merged[0].meta.get("spans_opening") is True
    assert merged[0].meta["bridged_gap_px"] == pytest.approx(gap)
    out = to_result(merged, PPF, {}, "vector")["walls"][0]
    assert out["spans_opening"] is True and out["bridged_gap_in"] == pytest.approx(10, abs=0.1)
    assert out["merged_pieces"] == 2


def test_t_junction_is_not_an_opening():
    """The faces of a wall break where another wall tees into it; that gap must not be flagged."""
    thk = inches(6)
    walls = [horiz(100, 0, 200 - thk / 2, thk), horiz(100, 200 + thk / 2, 400, thk),
             Wall(90.0, -200, 100, 300, thk)]  # vertical wall at x=200 running down from y=100
    stats: dict = {}
    out = clean_walls(walls, PPF, MAX_THK, 1.5 * PPF, stats)
    assert stats["spans_opening"] == 0
    assert not any(w.meta.get("spans_opening") for w in out)


def test_clean_walls_keeps_real_opening_flag():
    """Same split with nothing crossing the gap: that is an opening and stays flagged."""
    gap = inches(10)
    walls = [horiz(100, 0, 200, inches(6)), horiz(100, 200 + gap, 400, inches(6))]
    stats: dict = {}
    clean_walls(walls, PPF, MAX_THK, 1.5 * PPF, stats)
    assert stats["spans_opening"] == 1
    assert stats["bridged_walls_lf"] == pytest.approx((400) / PPF, abs=0.1)


def test_merge_does_not_flag_overlap():
    walls = [horiz(100, 0, 200), horiz(100, 150, 400)]
    merged = merge_collinear(walls, gap=MERGE_GAP)
    assert len(merged) == 1
    assert not merged[0].meta.get("spans_opening")


# ---- whole cleanup -----------------------------------------------------------
def _plan():
    """Two rooms with a doorway, a ladder of treads and a stray scrap."""
    v = lambda off, t0, t1: Wall(90.0, off, t0, t1, inches(6))  # noqa: E731
    return [horiz(0, 0, 100), horiz(100, 0, 40), horiz(100, 40 + inches(10), 100),
            v(0, 0, 100), v(-100, 0, 100), v(-50, 0, 100)] + \
           [horiz(200 + i * inches(11), 300, 300 + inches(36)) for i in range(6)]


def test_clean_walls_is_idempotent():
    """Same input twice -> identical output (no hidden state, no order dependence)."""
    outs = []
    for _ in range(2):
        stats: dict = {}
        res = clean_walls(copy.deepcopy(_plan()), PPF, MAX_THK, 1.5 * PPF, stats)
        outs.append((to_result(res, PPF, dict(stats), "vector"), stats))
    assert outs[0] == outs[1]


def test_clean_walls_reports_new_counters():
    stats: dict = {}
    clean_walls(copy.deepcopy(_plan()), PPF, MAX_THK, 1.5 * PPF, stats)
    assert stats["ladder_removed"] == 6
    assert stats["spans_opening"] >= 1 and stats["bridged_walls_lf"] > 0


# ---- rejected candidates stay reviewable (Task 3) ----------------------------
def test_ladder_of_11in_treads_is_rejected_not_lost():
    """6 treads, 11" thick (paired tread lines), next to a room: all 6 come back as rejected 'ladder'."""
    v = lambda off, t0, t1: Wall(90.0, off, t0, t1, inches(6))  # noqa: E731
    room = [horiz(0, 0, 100), horiz(100, 0, 100), v(0, 0, 100), v(-100, 0, 100)]
    treads = [horiz(200 + i * inches(22), 0, inches(48), thk=inches(11)) for i in range(6)]
    stats: dict = {}
    clean_walls(room + treads, PPF, MAX_THK, 1.5 * PPF, stats)
    ladders = [w for w, why in stats["rejected"] if why == "ladder"]
    assert len(ladders) == 6
    assert sorted(w.off for w in ladders) == sorted(t.off for t in treads)


def test_to_result_moves_rejected_out_of_stats():
    stats: dict = {}
    walls = clean_walls(copy.deepcopy(_plan()), PPF, MAX_THK, 1.5 * PPF, stats)
    res = to_result(walls, PPF, stats, "vector")
    assert "rejected" not in res["stats"]  # stats stay numeric (WallDetectStats)
    rej = res["rejected"]
    assert [r["reason"] for r in rej].count("ladder") == 6
    assert all(r["length_ft"] > 0 and len(r["points"]) == 2 for r in rej)


def test_isolated_scrap_is_rejected():
    stats: dict = {}
    scrap = Wall(90.0, -400, 500, 500 + 2 * PPF, inches(6))  # 2 ft, touches nothing
    walls = clean_walls(copy.deepcopy(_plan()) + [scrap], PPF, MAX_THK, 1.5 * PPF, stats)
    iso = [w for w, why in stats["rejected"] if why == "isolated"]
    assert stats["isolated_removed"] == len(iso) >= 1
    assert any(w.off == scrap.off for w in iso) and all(w.off != scrap.off for w in walls)


def test_dashed_run_is_rejected_as_one_line():
    dash, gap = inches(12), inches(6)
    segs = [_to_seg(100 + i * (dash + gap), 50, 100 + i * (dash + gap) + dash, 50, 0.0) for i in range(6)]
    stats: dict = {}
    assert drop_dashed(segs, PPF, stats, 0.0) == []
    (w, why), = stats["rejected"]
    assert why == "dashed" and w.t0 == pytest.approx(100) and w.t1 == pytest.approx(100 + 5 * (dash + gap) + dash)


# ---- end to end on a drawn PDF, in real units (Task 7 layer 1) ----------------
def _two_faces(thk_in, length_ft=20.0, grey=0.0):
    """1/8" = 1'-0" sheet (9 pt per foot): one wall drawn as two parallel lines."""
    doc = fitz.open()
    page = doc.new_page(width=600, height=400)
    y, d = 100, thk_in / 12 * 9
    for yy in (y, y + d):
        page.draw_line((100, yy), (100 + length_ft * 9, yy), width=1.0, color=(grey, grey, grey))
    return doc, page


@pytest.mark.parametrize("grey,kept", [(0.0, True), (0.13, True), (0.6, False)])
def test_dark_grey_cad_black_is_kept_light_grey_dropped(grey, kept):
    """Some CAD exports draw black as dark grey; a 0.05 limit once dropped every wall on such a sheet."""
    from app.services.detection.wall_detect import detect
    doc, page = _two_faces(6, grey=grey)
    assert bool(detect(page, 150, 150 * 0.125)["walls"]) is kept


@pytest.mark.parametrize("thk_in", [5, 8, 12])
def test_two_faces_make_one_wall_in_real_units(thk_in):
    from app.services.detection.wall_detect import detect
    doc, page = _two_faces(thk_in)
    walls = detect(page, 150, 150 * 0.125)["walls"]
    assert len(walls) == 1
    assert walls[0]["thickness_in"] == pytest.approx(thk_in, abs=0.5)
    assert walls[0]["length_ft"] == pytest.approx(20, rel=0.02)


def test_wall_crossing_selection_is_clipped_to_it():
    from app.services.detection.wall_detect import detect
    doc, page = _two_faces(6, length_ft=40)  # wall from x=100 to 460 pt
    k = 150 / 72
    box = [250 * k, 50 * k, 340 * k, 150 * k]  # 90 pt wide = 10 ft
    walls = detect(page, 150, 150 * 0.125, box)["walls"]
    assert len(walls) == 1 and walls[0]["length_ft"] == pytest.approx(10, rel=0.02)


def test_demo_truth_matches_seed_total():
    from app.seed import DEMO_EXPECTED_LF
    from evals.fixtures import PPF, demo_walls_px
    lf = sum(((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 for a, b in (w["points"] for w in demo_walls_px())) / PPF
    assert lf == pytest.approx(DEMO_EXPECTED_LF, abs=0.01)


def test_scope_by_tags_drops_untagged_walls_unlike_the_tagged_ones():
    from app.services.detection.wall_detect import Wall, scope_by_tags

    ppf = 10.0  # 10 px per ft; thickness px = inches / 12 * ppf
    def wall(thk_in, len_ft, tag=""):
        return Wall(angle=0, off=0, t0=0, t1=len_ft * ppf, thickness=thk_in / 12 * ppf, tag=tag)
    tagged = [wall(4.75, 20, "2a") for _ in range(6)] + [wall(6.5, 20, "1") for _ in range(6)]
    keep = wall(4.5, 10)                 # like a tagged wall
    thick = wall(12, 10)                 # exterior: unlike every tagged thickness
    long_ = wall(6.5, 45)                # right thickness, but a 45 ft untagged run
    long_tagged = wall(6.5, 45, "4")     # a tag always wins, however long
    stats = {}
    kept = scope_by_tags(tagged + [keep, thick, long_, long_tagged], ppf, stats)
    assert keep in kept and long_tagged in kept and thick not in kept and long_ not in kept
    assert stats["tag_scope_removed"] == 2 and [r for _, r in stats["rejected"]] == ["thickness_not_like_tagged", "long_untagged"]


def test_scope_by_tags_keeps_everything_without_tags():
    from app.services.detection.wall_detect import Wall, scope_by_tags

    walls = [Wall(angle=0, off=0, t0=0, t1=500, thickness=10)]
    assert scope_by_tags(walls, 10.0, {}) == walls


def test_scope_by_tags_stays_off_with_only_a_few_tags():
    """The demo plan tags 3 walls: too little to learn the drywall thickness from."""
    from app.services.detection.wall_detect import Wall, scope_by_tags

    ppf = 10.0
    walls = [Wall(angle=0, off=0, t0=0, t1=200, thickness=4, tag="A1") for _ in range(3)]
    walls += [Wall(angle=0, off=0, t0=0, t1=1200, thickness=10)]  # 120 ft, 12 in: kept
    assert scope_by_tags(walls, ppf, {}) == walls
