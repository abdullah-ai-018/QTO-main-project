import pytest
from PIL import Image, ImageDraw

from app.services.ai import llm, tag_locator as tl, vision_providers as vp

CATALOG = [{"tag": "WT-8"}, {"tag": "1C"}, {"tag": "LTB. 1"}]
IMAGE = Image.new("RGB", (1000, 800), "white")


def line(text, x, y, w=40, h=12):
    return {"text": text, "box": [x, y, x + w, y + h]}


def jev(probability=.95, calls=None, presence=0.0):
    """Stub for Jev: every yes/no answer is `probability`; box questions return a fixed region. The presence questions
    (keys "p0", "p1"... asked when the text layer found nothing) answer `presence`: 0 by default, so tags the text
    already found are not searched for again on the image."""
    def ask(state, questions, png):
        if calls is not None:
            calls.append(list(questions))
        answers = {}
        for key, question in questions.items():
            if question["type"] == "noul":
                answers[key] = {"noul": presence if key.startswith("p") else probability}
            else:
                answers[key] = {"box": {"left": .2, "top": .4, "right": .3, "bottom": .45}, "confidence": .9}
        return answers, {"model": "jev-test", "calls": 1}
    return ask


def test_text_layer_callouts_are_boxed_where_they_are_printed(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev())
    lines = [line("WT-8", 100, 200), line("WT – 8", 300, 220, 50), line("WT-10", 500, 200), line("1C", 400, 400, 20),
             line("LTB. 1", 600, 300, 50)]
    found, usage = tl.locate_tags(IMAGE, lines, CATALOG, "text")
    got = [(item["tag"], item["detection_box"]) for item in found]
    # WT-10 is another tag, and every separator spelling of WT-8 matches.
    assert sorted(got) == sorted([("WT-8", [100, 200, 140, 212]), ("WT-8", [300, 220, 350, 232]),
                                  ("1C", [400, 400, 420, 412]), ("LTB. 1", [600, 300, 650, 312])])
    assert all(item["evidence"]["kind"] == "tag_callout" and item["evidence"]["source"] == "text" for item in found)
    assert usage["coverage"]["tier"] == "text" and usage["coverage"]["callouts_found"] == 4
    assert usage["model"] == "jev-test"


def test_tag_inside_a_line_gets_only_its_own_rectangle(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev())
    found, _ = tl.locate_tags(IMAGE, [line("TYPE 1C", 100, 100, 70)], CATALOG, "text")
    x0, _, x1, _ = found[0]["detection_box"]
    assert 100 < x0 < x1 <= 170 and x1 - x0 < 40


def test_notes_column_legend_rows_and_note_text_are_not_callouts(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev())
    lines = [
        line("1C", 400, 400, 20),                    # the real callout
        line("1C", 900, 400, 20),                    # right-hand notes column
        line("WT-8 GYPSUM BOARD ON 3-5/8 METAL STUDS EACH SIDE", 100, 600, 380),  # note text
        line("1C", 100, 700, 20),                    # sheet's own legend row
    ]
    found, usage = tl.locate_tags(IMAGE, lines, CATALOG, "text", [[90, 690, 140, 720]])
    assert [(item["tag"], item["detection_box"][:2]) for item in found] == [("1C", [400, 400])]
    excluded = usage["coverage"]["excluded"]
    assert excluded["side_panel"] == 1 and excluded["note_text"] == 1 and excluded["definition_rows"] == 1


def test_callout_inside_a_block_of_long_notes_is_excluded(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev())
    notes = [line("ALL PARTITIONS SHALL BE FIRE RATED AS NOTED", 100, 100 + 14 * i, 300) for i in range(5)]
    found, usage = tl.locate_tags(IMAGE, [*notes, line("1C", 410, 130, 20), line("1C", 600, 500, 20)], CATALOG, "text")
    assert [item["detection_box"][:2] for item in found] == [[600, 500]]
    assert usage["coverage"]["excluded"]["notes_or_legend_block"] == 1


def test_the_right_hand_notes_and_title_column_is_never_marked(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev())
    found, usage = tl.locate_tags(IMAGE, [line("1C", 900, 400, 20)], CATALOG, "text")
    assert usage["coverage"]["excluded"]["side_panel"] == 1
    assert all(item["evidence"]["source"] == "jev" for item in found)  # only what Jev boxes on the drawing itself


def test_a_title_block_is_found_by_its_rule_and_tags_beside_it_are_kept(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev())
    page = Image.new("RGB", (1000, 800), "white")
    ImageDraw.Draw(page).line([(850, 10), (850, 790)], fill="black", width=3)
    fields = [line("PROJECT NO", 870, 600, 80), line("DRAWN BY", 870, 640, 80), line("A-101", 900, 760, 50)]
    found, usage = tl.locate_tags(page, [*fields, line("1C", 810, 400, 20), line("1C", 880, 300, 20)], CATALOG, "text")
    assert [item["detection_box"][0] for item in found] == [810]  # near the edge, but on the drawing
    assert usage["coverage"]["excluded"]["side_panel"] == 1


def test_a_row_of_a_keynote_list_is_not_a_callout_but_a_tag_with_nothing_beside_it_is(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev())
    lines = [line("KEYNOTES", 100, 100, 80), line("1C", 100, 125, 20), line("PROVIDE NEW PARTITION", 130, 125, 150),
             line("1C", 140, 150, 20)]
    found, usage = tl.locate_tags(IMAGE, lines, CATALOG, "text")
    assert [item["detection_box"][:2] for item in found] == [[140, 150]]
    assert usage["coverage"]["excluded"]["list_rows"] == 1


def test_ocr_lines_are_the_second_tier(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev())
    found, usage = tl.locate_tags(IMAGE, [line("1C", 300, 300, 20)], CATALOG, "ocr")
    assert found[0]["evidence"]["source"] == "ocr" and usage["coverage"]["tier"] == "ocr"


def test_jev_boxes_tag_symbols_when_the_page_has_no_readable_text(monkeypatch):
    calls = []
    monkeypatch.setattr(vp, "ask_jev", jev(calls=calls, presence=.95))
    image = Image.new("RGB", (800, 600), "white")
    found, usage = tl.locate_tags(image, [], [{"tag": "1C"}], None)
    assert len(found) == 1
    item = found[0]
    assert item["tag"] == "1C" and item["detection_box"] == [160., 240., 240., 270.]
    assert item["evidence"]["source"] == "jev" and item["evidence"]["kind"] == "tag_callout"
    assert usage["coverage"]["tier"] == "jev"
    # Presence then box. A tag callout is never confused with a wall run.
    assert calls == [["p0"], ["b0"]]
    assert "wall run" not in str(calls)


def test_jev_fallback_runs_when_the_text_layer_has_no_catalog_tag(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev(presence=.95))
    found, usage = tl.locate_tags(Image.new("RGB", (800, 600)), [line("SALON", 10, 10)], [{"tag": "1C"}], "text")
    assert found and usage["coverage"]["tier"] == "jev"


def test_a_lettered_callout_jev_doubts_is_kept_and_flagged_never_dropped(monkeypatch):
    """Jev scored real printed wall tags as low as 0.13: a text match of a wall-type tag is marked, flagged for review."""
    monkeypatch.setattr(vp, "ask_jev", jev(probability=.04))
    found, usage = tl.locate_tags(IMAGE, [line("1C", 400, 400, 20), line("WT-8", 100, 200)], CATALOG, "text")
    assert {item["tag"] for item in found} == {"1C", "WT-8"}
    assert all(item["requires_review"] for item in found)
    assert usage["coverage"]["excluded"]["not_wall_tags"] == 0


def test_an_unsure_wall_tag_is_kept_for_review(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev(probability=.6))
    found, _ = tl.locate_tags(IMAGE, [line("1C", 400, 400, 20)], CATALOG, "text")
    assert len(found) == 1 and found[0]["requires_review"] and found[0]["confidence"] == .6


def test_high_probability_confirms_without_review(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev(probability=.97))
    found, _ = tl.locate_tags(IMAGE, [line("1C", 400, 400, 20)], CATALOG, "text")
    assert found[0]["confidence"] == .97 and not found[0]["requires_review"]


def test_jev_verification_failure_keeps_every_tag_flagged_for_review(monkeypatch):
    def broken(state, questions, png):
        raise llm.AIError("Jev is temporarily unavailable.")

    monkeypatch.setattr(vp, "ask_jev", broken)
    found, usage = tl.locate_tags(IMAGE, [line("1C", 400, 400, 20)], CATALOG, "text")
    assert len(found) == 1 and found[0]["requires_review"]
    assert "could not finish" in usage["coverage"]["verification_warning"]


def test_duplicate_boxes_are_merged_but_repeated_callouts_are_kept(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev())
    lines = [line("1C", 400, 400, 20), line("1C", 401, 400, 20), line("1C", 700, 500, 20)]
    found, _ = tl.locate_tags(IMAGE, lines, CATALOG, "text")
    assert [item["detection_box"][:2] for item in found] == [[400, 400], [700, 500]]


def test_no_catalog_tags_reports_a_coverage_gap(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev())
    found, usage = tl.locate_tags(IMAGE, [line("1C", 400, 400, 20)], [], "text")
    assert found == [] and "No wall tags" in usage["coverage"]["limited_regions"][0]["reason"]


@pytest.mark.parametrize("tag,text,hit", [("WT-1", "WT-10", False), ("W5", "W50I", False), ("A2", "A2:", True),
                                           ("1C", "01C", False)])
def test_tag_boundaries(tag, text, hit):
    assert bool(tl._tag_pattern(tag).search(text)) is hit


def test_numbered_wall_tags_are_marked_only_where_jev_confirms_a_wall_tag(monkeypatch):
    """A bare number is also a room number, grid bubble or dimension: it is searched only where it is printed
    alone, and kept only when Jev says it is a wall-type callout."""
    catalog = [{"tag": "3"}, {"tag": "WT-8"}]
    lines = [line("3", 200, 200, 10), line("(3)", 400, 300, 20), line("TYPE 3", 600, 400, 40),
             line("103", 300, 500, 20), line("13'-3\"", 100, 600, 40), line("SEE 3/A-501", 500, 600, 60),
             line("WT-8", 100, 100)]
    monkeypatch.setattr(vp, "ask_jev", jev(.9))
    found, usage = tl.locate_tags(IMAGE, lines, catalog, "text")
    marks = sorted((item["tag"], item["evidence"]["line_box"][0]) for item in found)
    assert marks == [("3", 200), ("3", 400), ("3", 600), ("WT-8", 100)]   # never 103, 13'-3" or a detail reference

    monkeypatch.setattr(vp, "ask_jev", jev(.2))                            # Jev: not a wall tag (a grid bubble)
    found, usage = tl.locate_tags(IMAGE, lines, catalog, "text")
    assert [item["tag"] for item in found] == ["WT-8"]                     # the lettered tag is never dropped
    assert usage["coverage"]["excluded"]["numbers_not_wall_tags"] == 3

    def down(state, questions, png):
        raise llm.AIError("Jev is down")

    monkeypatch.setattr(vp, "ask_jev", down)                                # unverified numbers are not marked
    found, usage = tl.locate_tags(IMAGE, lines, catalog, "text")
    assert [item["tag"] for item in found] == ["WT-8"] and found[0]["requires_review"] is True


def test_a_lettered_tag_the_text_missed_is_searched_on_the_image(monkeypatch):
    """The text layer finds 2A but not WT-8 on this plan: WT-8 is still looked for on the image, so no tag is left
    unmarked (the cause of the 2A that was not marked on one floor)."""
    monkeypatch.setattr(vp, "ask_jev", jev(presence=.95))
    found, usage = tl.locate_tags(IMAGE, [line("1C", 400, 400, 20)], CATALOG, "text")
    assert {item["tag"] for item in found} == {"1C", "WT-8", "LTB. 1"}
    assert usage["coverage"]["missing_on_text"] == ["WT-8", "LTB. 1"]
    assert [item["evidence"]["source"] for item in found if item["tag"] == "1C"] == ["text"]


def test_a_bare_number_is_marked_above_the_floor_and_flagged_unless_sure(monkeypatch):
    """A bare number printed in a wall-type symbol is marked when Jev scores it above the floor (0.25), and flagged
    for review below 0.75 (real stair-partition '4' callouts scored 0.27 to 0.64)."""
    monkeypatch.setattr(vp, "ask_jev", jev(probability=.3))
    found, usage = tl.locate_tags(IMAGE, [line("4", 200, 200, 10)], [{"tag": "4"}], "text")
    assert len(found) == 1 and found[0]["requires_review"] is True

    monkeypatch.setattr(vp, "ask_jev", jev(probability=.2))
    found, usage = tl.locate_tags(IMAGE, [line("4", 200, 200, 10)], [{"tag": "4"}], "text")
    assert found == [] and usage["coverage"]["excluded"]["numbers_not_wall_tags"] == 1


def test_a_single_letter_tag_is_marked_only_where_it_is_printed_alone_and_jev_finds_it_possible(monkeypatch):
    """A lone "A" is also a grid bubble or a detail mark: it needs a better score than a bare number (0.55)."""
    lines = [line("A", 200, 200, 10), line("(A)", 400, 300, 20), line("A ROOM", 600, 400, 40), line("RM A", 700, 500, 30)]
    monkeypatch.setattr(vp, "ask_jev", jev(probability=.4))
    found, usage = tl.locate_tags(IMAGE, lines, [{"tag": "A"}], "text")
    assert found == [] and usage["coverage"]["excluded"]["numbers_not_wall_tags"] == 2

    monkeypatch.setattr(vp, "ask_jev", jev(probability=.7))
    found, usage = tl.locate_tags(IMAGE, lines, [{"tag": "A"}], "text")
    assert sorted(item["evidence"]["line_box"][0] for item in found) == [200, 400]  # never "A ROOM" or "RM A"
    assert all(item["requires_review"] for item in found)  # 0.7 is below the confirmed level


def test_a_number_over_a_sheet_number_is_a_detail_bubble_not_a_wall_tag(monkeypatch):
    """Real marks of a plan: the "1" of a section bubble ("1" over "A-302") was marked as wall type 1."""
    monkeypatch.setattr(vp, "ask_jev", jev(.9))
    lines = [line("1", 200, 200, 10), line("A-302", 190, 214, 40), line("1", 500, 300, 10), line("A-210", 495, 360, 40)]
    found, usage = tl.locate_tags(IMAGE, lines, [{"tag": "1"}], "text")
    assert [item["evidence"]["line_box"][0] for item in found] == [500]  # the second is far from its sheet number
    assert usage["coverage"]["excluded"]["detail_references"] == 1


def test_a_letter_of_an_elevation_marker_is_not_a_wall_tag(monkeypatch):
    """Views "A" to "D" around an elevation sheet number: the one to its left is beside it, not over or under it."""
    monkeypatch.setattr(vp, "ask_jev", jev(.9))
    lines = [line("A-8.0", 400, 400, 47, 20), line("D", 417, 332, 14, 20), line("C", 359, 389, 14, 20),
             line("B", 417, 448, 14, 20), line("C", 200, 200, 14, 20),
             line("C", 700, 600, 14, 20), line("A-9.0", 718, 600, 47, 20)]  # beside a sheet number but alone: a tag
    found, usage = tl.locate_tags(IMAGE, lines, [{"tag": "C"}], "text")
    assert [item["evidence"]["line_box"][0] for item in found] == [200, 700]
    assert usage["coverage"]["excluded"]["detail_references"] == 1


def picture(presence=.95, box_confidence=.9):
    """Jev finds every tag it is asked about in the same place (160..240 x 240..270 of an 800 x 600 page)."""
    def ask(state, questions, png):
        answers = {}
        for key, question in questions.items():
            if question["type"] == "noul":
                answers[key] = {"noul": presence if key.startswith("p") else .9}
            else:
                answers[key] = {"box": {"left": .2, "top": .4, "right": .3, "bottom": .45}, "confidence": box_confidence}
        return answers, {"model": "jev-test", "calls": 1}
    return ask


@pytest.mark.parametrize("presence,box_confidence", [(.59, .39), (.58, .9), (.9, .44)])
def test_an_unsure_picture_mark_is_not_shown_on_a_page_with_readable_text(monkeypatch, presence, box_confidence):
    monkeypatch.setattr(vp, "ask_jev", picture(presence, box_confidence))
    page = Image.new("RGB", (800, 600))
    found, usage = tl.locate_tags(page, [line("UNIT 1", 10, 10)], [{"tag": "3E"}], "text")
    assert found == [] and usage["coverage"]["excluded"]["unsupported_picture_marks"] == 1
    found, _ = tl.locate_tags(page, [], [{"tag": "3E"}], None)  # a scan has nothing else to go on
    assert len(found) == 1 and found[0]["requires_review"]


def test_a_picture_mark_that_looks_like_a_symbol_or_sits_on_other_text_is_not_shown(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", picture())
    page = Image.new("RGB", (800, 600))
    # "1C" is drawn like the intercom symbol "IC": beside tags the text does read, the picture alone is not enough.
    found, _ = tl.locate_tags(page, [line("3A", 400, 400, 20)], [{"tag": "3A"}, {"tag": "1C"}], "text")
    assert [item["tag"] for item in found] == ["3A"]
    # Where the picture reads "2B", the page prints "EL".
    found, _ = tl.locate_tags(page, [line("3A", 400, 400, 20), line("EL", 170, 242, 60, 26)],
                              [{"tag": "3A"}, {"tag": "2B"}], "text")
    assert [item["tag"] for item in found] == ["3A"]
    found, _ = tl.locate_tags(page, [line("3A", 400, 400, 20)], [{"tag": "3A"}, {"tag": "2B"}], "text")
    assert sorted(item["tag"] for item in found) == ["2B", "3A"]


def _keynote_sheet(*plan):
    """A plan that prints a keynote list in its notes column, then bare numbers on the drawing."""
    return [line("PLAN KEYNOTE LEGEND", 820, 40, 140), line("1", 820, 60, 8), line("PATCH EXISTING SLAB", 840, 60, 120),
            line("2  PROVIDE WOOD BLOCKING", 820, 80, 150), line("3", 820, 100, 8),
            line("EXISTING MASONRY WALL TO REMAIN", 840, 100, 150), *plan]


def test_a_number_named_in_the_sheets_keynote_list_is_not_marked_as_a_wall_tag(monkeypatch):
    """A keynote number in a circle or hexagon is only a bare number in the text layer: the list says what it is."""
    monkeypatch.setattr(vp, "ask_jev", jev(.9))
    lines = _keynote_sheet(line("1", 200, 200, 10), line("2", 300, 300, 10), line("4", 400, 400, 10))
    found, usage = tl.locate_tags(IMAGE, lines, [{"tag": "1"}, {"tag": "2"}, {"tag": "4"}], "text")
    assert [item["tag"] for item in found] == ["4"]  # 4 is not in the list, so it can be a wall tag
    assert usage["coverage"]["excluded"]["keynotes"] >= 2


def test_a_keynote_number_whose_note_is_about_a_wall_is_kept_for_review(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev(.99))
    found, _ = tl.locate_tags(IMAGE, _keynote_sheet(line("3", 200, 200, 10)), [{"tag": "3"}], "text")
    on_plan = [item for item in found if item["evidence"]["line_box"][0] == 200]
    assert on_plan and on_plan[0]["requires_review"] and "keynote" in on_plan[0]["evidence"]["note"]


@pytest.mark.parametrize("heading", ["GENERAL NOTES", "WALL TYPES", "NOTES"])
def test_other_numbered_lists_do_not_hide_numbered_wall_tags(monkeypatch, heading):
    monkeypatch.setattr(vp, "ask_jev", jev(.9))
    lines = [line(heading, 820, 40, 100), line("1  VERIFY ALL DIMENSIONS IN FIELD", 820, 60, 150), line("1", 200, 200, 10)]
    found, _ = tl.locate_tags(IMAGE, lines, [{"tag": "1"}], "text")
    assert [item["evidence"]["line_box"][0] for item in found] == [200]


def test_a_keynote_list_does_not_touch_lettered_tags(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev(.9))
    found, usage = tl.locate_tags(IMAGE, _keynote_sheet(line("1C", 200, 200, 20)), CATALOG, "text")
    assert [item["tag"] for item in found] == ["1C"] and "keynotes" not in usage["coverage"]["excluded"]


def test_a_letter_beside_a_detail_bubble_with_only_numbers_near_is_a_wall_tag(monkeypatch):
    """"F" right of the bubble "4 over A-8.0", with keynotes "13" and "14" near it: no other view letter, a wall tag."""
    monkeypatch.setattr(vp, "ask_jev", jev(.9))
    lines = [line("A-8.0", 300, 300, 48, 20), line("4", 318, 277, 11, 19), line("13", 237, 323, 21, 19),
             line("14", 238, 282, 21, 19), line("F", 382, 306, 12, 20)]
    found, usage = tl.locate_tags(IMAGE, lines, [{"tag": "F"}], "text")
    assert [item["evidence"]["line_box"][0] for item in found] == [382]
    assert "detail_references" not in usage["coverage"]["excluded"]
