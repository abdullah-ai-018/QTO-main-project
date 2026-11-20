import pytest
from PIL import Image

from app.services.ai import llm, tag_locator as tl, vision_providers as vp

CATALOG = [{"tag": "WT-8"}, {"tag": "1C"}, {"tag": "LTB. 1"}]
IMAGE = Image.new("RGB", (1000, 800), "white")


def line(text, x, y, w=40, h=12):
    return {"text": text, "box": [x, y, x + w, y + h]}


def jev(probability=.95, calls=None):
    """Stub for Jev: every yes/no answer is `probability`; box questions return a fixed region."""
    def ask(state, questions, png):
        if calls is not None:
            calls.append(list(questions))
        answers = {}
        for key, question in questions.items():
            if question["type"] == "noul":
                answers[key] = {"noul": probability}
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
    assert excluded["right_column"] == 1 and excluded["note_text"] == 1 and excluded["definition_rows"] == 1


def test_callout_inside_a_block_of_long_notes_is_excluded(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev())
    notes = [line("ALL PARTITIONS SHALL BE FIRE RATED AS NOTED", 100, 100 + 14 * i, 300) for i in range(5)]
    found, usage = tl.locate_tags(IMAGE, [*notes, line("1C", 410, 130, 20), line("1C", 600, 500, 20)], CATALOG, "text")
    assert [item["detection_box"][:2] for item in found] == [[600, 500]]
    assert usage["coverage"]["excluded"]["notes_or_legend_block"] == 1


def test_right_column_is_kept_for_review_when_it_is_the_only_match(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev())
    found, _ = tl.locate_tags(IMAGE, [line("1C", 900, 400, 20)], CATALOG, "text")
    assert len(found) == 1 and found[0]["requires_review"]
    assert "right-hand" in found[0]["evidence"]["note"]


def test_ocr_lines_are_the_second_tier(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev())
    found, usage = tl.locate_tags(IMAGE, [line("1C", 300, 300, 20)], CATALOG, "ocr")
    assert found[0]["evidence"]["source"] == "ocr" and usage["coverage"]["tier"] == "ocr"


def test_jev_boxes_tag_symbols_when_the_page_has_no_readable_text(monkeypatch):
    calls = []
    monkeypatch.setattr(vp, "ask_jev", jev(calls=calls))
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
    monkeypatch.setattr(vp, "ask_jev", jev())
    found, usage = tl.locate_tags(Image.new("RGB", (800, 600)), [line("SALON", 10, 10)], [{"tag": "1C"}], "text")
    assert found and usage["coverage"]["tier"] == "jev"


def test_a_low_probability_never_drops_a_located_tag(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", jev(probability=.04))
    found, _ = tl.locate_tags(IMAGE, [line("1C", 400, 400, 20), line("WT-8", 100, 200)], CATALOG, "text")
    assert len(found) == 2
    assert all(item["requires_review"] and item["confidence"] == .04 for item in found)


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
