import httpx
import pytest
from PIL import Image

from app.services.ai import llm, vision_providers as vp, wall_pipeline_providers as wp


HEADING = {"text": "WALL TYPES", "box": [20, 0, 200, 14]}  # a legend page prints its heading; a bare tag counts only beside it


def test_jev_classifies_and_extraction_keeps_every_tag_without_a_probability_filter(monkeypatch):
    def post(who, url, headers, body):
        assert who == "Jev"
        assert url.endswith("/v1/systemone")
        assert headers["TypeSafe-Danger-Zone-Images"] == "true"
        assert body["state"]["drawing"] in body["assets"]
        questions = body["questions"]
        assert "kind" in questions, "wall type extraction must not call Jev"
        answers = {
            "kind": {"choice": "wall_schedule", "confidence": .94},
            "wall_types": {"noul": .99},
        }
        return {"answers": answers, "model": "jev-1.14.0", "usage": {"input_tokens": 150}}

    monkeypatch.setattr(vp, "_post", post)
    image = Image.new("RGB", (800, 600), "white")
    source = "A2 Wall Type: Partition Wall; Thickness: 150 mm; Gypsum Board"
    lines = [{"text": source, "box": [20, 20, 400, 45]}, {"text": "X1", "box": [20, 160, 40, 177]}]
    lines.append(HEADING)
    classification, usage = wp.classify_page(image, lines, 4)
    assert classification["kind"] == "wall_schedule" and classification["has_wall_types"] is True
    assert usage == {"calls": 1, "input_tokens": 150, "output_tokens": 0, "model": "jev-1.14.0"}
    records, usage = wp.extract_wall_types(image, lines, 4)
    assert [record["tag"] for record in records] == ["A2", "X1"]
    assert records[0]["material"] == "Gypsum Board"
    assert records[0]["thickness"] == "150 mm"
    assert records[0]["assembly"] == "Partition Wall"
    assert records[0]["requires_review"] is False
    assert records[0]["evidence"] == {"page_number": 4, "text": source, "lines": [lines[0]]}
    assert records[1]["requires_review"] is True  # A tag without printed specifications is kept and only flagged.
    assert usage["calls"] == 0


def test_digit_first_and_short_legend_tags_are_all_extracted():
    rows = ["1A 5/8\" GWB ON 3-5/8\" METAL STUDS", "7A", "5E", "GL1 GLASS OFFICEFRONT SYSTEM WITH DOOR",
            "PW PRIVACY WALL BY FURNITURE VENDOR", "FL-1", "LTB. 1 PARAPET (TERRACE, ROOF)", "WT-10"]
    lines = [{"text": text, "box": [20, 30 + 60 * i, 330, 45 + 60 * i]} for i, text in enumerate(rows)]
    lines.append(HEADING)
    records, usage = wp.extract_wall_types(Image.new("RGB", (800, 600), "white"), lines, 3)
    assert [record["tag"] for record in records] == ["1A", "7A", "5E", "GL1", "PW", "FL-1", "LTB. 1", "WT-10"]
    assert usage["calls"] == 0


def test_sheet_numbers_and_window_rows_are_not_extracted_as_tags():
    rows = ["A-202 BUILDING ELEVATION - EAST", "LP-101 LIGHTING SCHEDULES", "R-21 BATT INSULATION", "WT-8"]
    lines = [{"text": text, "box": [20, 30 + 60 * i, 330, 45 + 60 * i]} for i, text in enumerate(rows)]
    lines.append(HEADING)
    records, _ = wp.extract_wall_types(Image.new("RGB", (800, 600), "white"), lines, 2)
    assert [record["tag"] for record in records] == ["WT-8"]


def test_jev_requires_native_presence_and_unpads_detection_coordinates(monkeypatch):
    seen = []

    def ask(state, questions, image):
        seen.append(state)
        box = {"left": .2, "right": .8, "top": .2, "bottom": .4}
        answers = {"present0": {"noul": .95}, "box0": {"box": box, "confidence": .9}}
        if "count" in questions:
            # The documented Box primitive also returns coordinates for absent walls.
            answers["present0"]["noul"] = .1
            answers["count"] = {"choice": "none", "confidence": .9}
        return answers, {"model": "jev-1.14.0", "calls": 1}

    monkeypatch.setattr(vp, "ask_jev", ask)
    image = Image.new("RGB", (600, 450), "white")
    lines = [{"text": "A2", "box": [120, 140, 140, 150]}]
    walls, usage = wp.identify_walls(image, lines, [{"tag": "A2"}], [100, 100, 400, 240])
    assert len(walls) == 1
    assert walls[0]["detection_box"] == [160., 156., 340., 212.]
    assert walls[0]["tag"] == "A2" and not walls[0]["requires_review"]
    assert len(seen) == usage["calls"] == 2
    assert usage["coverage"]["limited_regions"] == []


def test_jev_refines_crowded_regions_and_reports_remaining_coverage_gaps(monkeypatch):
    def ask(state, questions, image):
        answers = {}
        for key, question in questions.items():
            answers[key] = {
                "choice": {"choice": "several", "confidence": .95},
                "noul": {"noul": .1},
                "box": {"box": None},
            }[question["type"]]
        return answers, {"model": "jev-1.14.0", "calls": 1}

    monkeypatch.setattr(vp, "ask_jev", ask)
    walls, usage = wp.identify_walls(Image.new("RGB", (800, 600)), [], [])
    assert walls == []
    assert usage["calls"] == 5
    assert usage["coverage"]["regions_checked"] == 3
    assert [region["box"] for region in usage["coverage"]["limited_regions"]] == [
        [0, 0, 400, 600], [400, 0, 800, 600],
    ]


def test_jev_reports_no_wall_runs_and_no_readable_type_candidates(monkeypatch):
    monkeypatch.setattr(vp, "ask_jev", lambda *_: ({
        "present0": {"noul": .1}, "box0": {"box": None},
        "count": {"choice": "none", "confidence": .9},
    }, {"calls": 1}))
    image = Image.new("RGB", (800, 600))
    walls, usage = wp.identify_walls(image, [], [])
    assert not walls and usage["coverage"]["walls_found"] == 0
    assert "could not establish" in usage["coverage"]["limited_regions"][0]["reason"]
    types, usage = wp.extract_wall_types(image, [{"text": "No tags", "box": [20, 20, 40, 30]}], 1)
    assert not types and usage["extraction_warning"]


def test_wall_callouts_match_different_printed_separators():
    lines = [{"text": "WALL TYPE: WT – 10", "box": [30, 30, 120, 45]}]
    result = wp._tag_callouts(lines, [0, 0, 600, 400], {wp.tag_key("WT-10"): {"tag": "WT-10"}})
    assert [item["tag"] for item in result] == ["WT-10"]


@pytest.mark.parametrize("has_link,wanted", [(True, "WT-10"), (False, None)])
def test_visual_tag_mapping_requires_evidence_of_a_printed_link(monkeypatch, has_link, wanted):
    def ask(state, questions, image):
        if "linked" in questions:
            assert questions["tag"]["criteria"]["t0"] == "WT-10"
            return {"tag": {"choice": "t0", "confidence": .92},
                    "linked": {"noul": .88 if has_link else .12}}, {"calls": 1}
        return {"count": {"choice": "one", "confidence": .91}, "present0": {"noul": .9},
                "box0": {"box": {"left": .2, "right": .5, "top": .3, "bottom": .4}, "confidence": .92}}, {"calls": 1}

    monkeypatch.setattr(vp, "ask_jev", ask)
    walls, usage = wp.identify_walls(Image.new("RGB", (800, 600)), [], [{"tag": "WT-10"}])
    assert len(walls) == 1 and walls[0]["tag"] == wanted
    assert usage["coverage"]["callouts_found"] == 0
    assert usage["coverage"]["walls_linked"] == int(has_link)


def test_gemini_uses_the_original_page_axes_and_rejects_missing_wall_ids(monkeypatch):
    def gemini(system, prompt, schema, images):
        assert len(images) == 3
        assert "Wall 7" in prompt and "both visible physical side boundaries" in prompt
        def points(y):
            return [{"x": 125, "y": y}, {"x": 375, "y": y}]

        return {"walls": [{
            "id": "Wall 7", "boundaries": [points(200), points(220)], "centerline": points(210),
            "confidence": .85, "reason": "Two visible sides",
        }]}, {"model": "gemini-4-hydrogen"}

    monkeypatch.setattr(vp, "ask_gemini", gemini)
    image = Image.new("RGB", (800, 600), "white")
    wall = {"id": "Wall 7", "detection_box": [100, 115, 300, 140], "scope": [50, 50, 500, 400]}
    result, usage = wp.annotate_walls(image, [wall])
    assert result["Wall 7"]["boundaries"] == [[[100, 120], [300, 120]], [[100, 132], [300, 132]]]
    assert result["Wall 7"]["centerline"] == [[100, 126], [300, 126]]
    assert usage["calls"] == 1
    monkeypatch.setattr(vp, "ask_gemini", lambda *_: ({"walls": [{"id": "Wall 7"}, {"id": "Wall 7"}]}, {"calls": 1}))
    with pytest.raises(llm.AIError, match="duplicate"):
        wp.annotate_walls(image, [wall])
    monkeypatch.setattr(vp, "ask_gemini", lambda *_: ({"walls": []}, {"calls": 1}))
    with pytest.raises(llm.AIError, match="omitted") as exc:
        wp.annotate_walls(image, [wall])
    assert exc.value.usage["calls"] == 1


@pytest.mark.parametrize("x,y", [(-1, 0), (1001, 0), (True, 0), (float("nan"), 0), (0, float("inf"))])
def test_gemini_rejects_invalid_normalized_coordinates(x, y):
    with pytest.raises(llm.AIError, match="outside the floor plan"):
        wp._path([{"x": 0, "y": 0}, {"x": x, "y": y}], (800, 600), wp._usage())


def test_gemini_splits_a_batch_on_token_limit_and_accounts_for_all_attempts(monkeypatch):
    def gemini(system, prompt, schema, images):
        if len(images) > 3:
            raise vp.GeminiOutputLimit({"calls": 2, "input_tokens": 2})
        wall_id = "wall-a" if "wall-a" in prompt else "wall-b"
        return {"walls": [{
            "id": wall_id, "boundaries": [], "centerline": [],
            "confidence": None, "reason": "Two distinct sides could not be established.",
        }]}, {"calls": 1, "input_tokens": 1}

    monkeypatch.setattr(vp, "ask_gemini", gemini)
    image = Image.new("RGB", (800, 600), "white")
    walls = [{"id": key, "detection_box": [100, 115, 300, 140]} for key in ("wall-a", "wall-b")]
    result, usage = wp.annotate_walls(image, walls)
    assert set(result) == {"wall-a", "wall-b"}
    assert usage["calls"] == usage["input_tokens"] == 4


def test_claude_uplifts_source_page_and_only_returns_an_assessment(monkeypatch):
    def claude(system, content, schema, max_tokens, model):
        assert schema == wp.VERIFY_SCHEMA
        assert any("Original PDF wall information page, source sheet ID page-4" in block.get("text", "")
                   for block in content)
        assert any("Printed source detail for type A2 on sheet page-4" in block.get("text", "") for block in content)
        assert any("never direct execution, remove a wall or modify its data" in block.get("text", "")
                   for block in content)
        return {"walls": [{
            "id": "wall-1", "status": "needs_review", "reason": "Second side obscured",
            "issues": ["Partial boundary"], "confidence": .81,
        }]}, {"model": "claude-test"}

    monkeypatch.setattr(llm, "extract_json", claude)
    image = Image.new("RGB", (800, 600), "white")
    evidence = {"sheet_id": "page-4", "tag": "A2", "evidence": {"lines": [{"box": [30, 30, 190, 80]}]}}
    wall = {"id": "wall-1", "tag": "A2", "detection_box": [100, 100, 300, 120],
            "annotation": {"boundaries": [[[100, 100], [300, 100]]]}, "wall_type": evidence}
    result, _ = wp.verify_walls(image, [wall], {"page-4": image})
    assert result["wall-1"]["status"] == "needs_review" and result["wall-1"]["issues"] == ["Partial boundary"]
    assert wall["annotation"]["boundaries"] == [[[100, 100], [300, 100]]]


def test_provider_transport_retries_transient_status_only(monkeypatch):
    sent = []

    def post(url, **kwargs):
        sent.append(url)
        status = 503 if len(sent) == 1 else 200
        return httpx.Response(status, request=httpx.Request("POST", url), json={"result": "ok"})

    monkeypatch.setattr(vp.httpx, "post", post)
    monkeypatch.setattr(vp, "sleep", lambda delay: None)
    assert vp._post("test model", "https://example.invalid/test", {}, {}) == {"result": "ok"}
    assert len(sent) == 2


def test_claude_mock_configuration_does_not_produce_a_synthetic_assessment(monkeypatch):
    monkeypatch.setattr(llm.settings, "ai_mock", True)
    with pytest.raises(llm.AIError, match="Turn off AI mock"):
        llm.extract_json("verify", [], wp.VERIFY_SCHEMA)


@pytest.mark.parametrize("tag,text,expected", [
    ("A-202", "A-202       BUILDING ELEVATION - EAST", True),
    ("A-401.00", "A-401.00 PARTITION TYPES", True),
    ("R-21", "R-21 BATT INSULATION R-VALUE = 13", True),
    ("W50I", "W50i F=0.264, C=0.355 <= 0.2 CFM/SF", True),
    ("W5", "W5 14'-5\" 8'-7\" LOW-E", True),
    ("LP-101", "LP-101 LIGHTING SCHEDULES", True),
    ("WT-10", "WT-10 GYPSUM BOARD 2 LAYERS 3-5/8\" METAL STUDS", False),
    ("GL1", "GL1 GLASS OFFICEFRONT SYSTEM WITH DOOR", False),
    ("PW", "PW PRIVACY WALL WITH BATT INSULATION", False),
    ("A2", "A2 Wall Type: Partition Wall; Thickness: 150 mm", False),
])
def test_non_wall_rows_are_excluded_before_jev_verification(tag, text, expected):
    assert wp._non_wall_row(tag, text) is expected


def test_window_labels_in_neighboring_cells_exclude_the_candidate():
    lines = [
        {"text": "W17", "box": [20, 100, 50, 115]},
        {"text": "LOW-E", "box": [60, 100, 110, 115]},
        {"text": "WT-11", "box": [20, 200, 60, 215]},
        {"text": "GYPSUM BOARD 2 LAYERS", "box": [70, 200, 240, 215]},
    ]
    assert [item["tag"] for item in wp._legend_candidates(lines)] == ["WT-11"]


def test_door_and_window_tag_families_are_not_wall_tags_unless_a_wall_material_is_printed():
    rows = ["D6B", "D4 DOOR", "DF1", "W1", "W3A", "MAX. 24", "2A 5/8\" GWB ON METAL STUDS",
            "W7 GYPSUM BOARD ON METAL STUDS", "6B"]
    lines = [{"text": text, "box": [20, 30 + 60 * i, 330, 45 + 60 * i]} for i, text in enumerate(rows)]
    lines.append(HEADING)
    records, _ = wp.extract_wall_types(Image.new("RGB", (800, 600), "white"), lines, 2)
    assert [record["tag"] for record in records] == ["2A", "W7", "6B"]


def test_pages_jev_did_not_flag_keep_only_tags_with_a_printed_specification():
    rows = ["2a", "2 HOUR RATED PARTITION w/ TWO LAYERS OF 5/8\" TYPE 'X' GWB", "9A", "DETAIL CALLOUT"]
    lines = [{"text": text, "box": [20, 30 + 60 * i, 330, 45 + 60 * i]} for i, text in enumerate(rows)]
    image = Image.new("RGB", (800, 600), "white")
    flagged, _ = wp.extract_wall_types(image, lines, 26)
    unflagged, usage = wp.extract_wall_types(image, lines, 26, specified_only=True)
    assert {record["tag"] for record in flagged} == {"2A"}  # "9A DETAIL CALLOUT" names no wall: it is not a wall type
    assert [record["tag"] for record in unflagged] == ["2A"] and not usage.get("extraction_warning")
    assert wp.extract_wall_types(image, [], 26, specified_only=True)[0] == []
    with pytest.raises(llm.AIError, match="no readable PDF text"):
        wp.extract_wall_types(image, [], 26)


def _rows(*texts):
    return [{"text": text, "box": [20, 30 + 60 * i, 330, 45 + 60 * i]} for i, text in enumerate(texts)]


BLANK = Image.new("RGB", (800, 600), "white")


def test_sheet_references_phone_lines_and_finish_codes_are_not_wall_types():
    """Real rows of the Spark Lake Grove set: drawing references, a contact block, finish and fixture codes, a code citation."""
    lines = _rows("A-6.2 18 13'-3\"", "A-7.0", "A117.1 - 2009 PER CHAPTER 11", "R11.4 CONTINUOUS INSULATION", "S3.1 Checked By: MDB",
                  "FAX. 201.896.9469 email@gkanda.biz", "TEL. 201.896.0333", "MT-03 EIFS-02 EIFS-06", "PS-01 CLEAR ANODIZED",
                  "SL-01 HOSE BIBB, TYP.", "MW-2 WALL SCONCE,", "2X BLOCKING AROUND ALL", "2B (UNPROTECTED) DR. DOOR",
                  "A1 202", "WT-8 5/8\" GWB ON METAL STUDS")
    for specified_only in (False, True):
        records, _ = wp.extract_wall_types(BLANK, lines, 1, specified_only=specified_only)
        assert [record["tag"] for record in records] == ["WT-8"], specified_only


def test_at_signs_in_construction_text_are_not_contact_lines():
    lines = _rows("1A 3-5/8\" METAL STUDS @ 16\" O.C. w/ 5/8\" GWB", "2B CMU WALL @ TUNNEL")
    records, _ = wp.extract_wall_types(BLANK, lines, 1)
    assert [record["tag"] for record in records] == ["1A", "2B"]


def _letter_legend():
    """A lettered partition legend as drawn on the Spark Lake Grove set: a big letter with its description beside it,
    a notes column further right, a callout number and a grid bubble elsewhere on the page."""
    def at(text, x, y, w=200, h=21):
        return {"text": text, "box": [x, y, x + w, y + h]}
    return [
        at("PARTITION TYPES", 360, 3409, 349, 39),
        at("A", 328, 3141, 28, 42), at("8\" CMU BLOCK WALL", 376, 3136), at("W/ 7/8\" HAT CHANNELS", 377, 3162),
        at("B", 972, 3140, 28, 42), at("CMU WALL W/ METAL STUD FUR OUT", 1021, 3134), at("NO INSULATION", 1020, 3181),
        at("C", 1678, 3142, 27, 40), at("8\" CMU FURRED OUT w/ 3-5/8\" METAL STUD w/ GYP. BD.", 1725, 3134),
        at("D", 2408, 3141, 27, 40), at("8\" CMU WALL (NON-RATED)", 2456, 3134),
        at("21. MILLWORK COUNTER SEATING - REFER TO SHEET A-8.0.", 4143, 3136, 650),
        at("2", 330, 2500, 20, 30), at("8\" CONCRETE MASONRY UNITS", 380, 2500),  # a numbered callout of a detail above
        at("D", 120, 1200, 30, 40), at("8\" CMU WALL AT GRID", 170, 1200),          # a grid bubble far above the legend
    ]


def test_a_lettered_partition_legend_is_read_beside_its_heading():
    records, _ = wp.extract_wall_types(BLANK, _letter_legend(), 4)
    tags = {record["tag"]: record for record in records}
    assert set(tags) == {"A", "B", "C", "D"}                       # not the callout "2", not the far grid letter
    assert tags["A"]["category"] == "masonry (CMU) wall"
    assert tags["C"]["category"].startswith("mixed construction")  # CMU furred out with studs and gypsum
    assert "MILLWORK" not in tags["D"]["description"]              # the notes column is not part of the description


def test_single_letters_are_not_wall_types_on_a_page_without_a_partition_types_heading():
    legend = [line for line in _letter_legend() if "PARTITION" not in line["text"]]
    records, _ = wp.extract_wall_types(BLANK, legend, 4)
    assert not {"A", "B", "C", "D"} & {record["tag"] for record in records}


def test_bare_finish_codes_on_a_page_without_a_wall_types_heading_are_not_wall_types():
    """Real rows of the Spark exterior elevations: "MT-03", "PC-01", "PS-01" stand alone beside material tags."""
    lines = _rows("MT-03", "PC-01", "PS-01", "SL-01", "MW-1")
    records, _ = wp.extract_wall_types(BLANK, lines, 11)
    assert records == []
    records, _ = wp.extract_wall_types(BLANK, [*lines, HEADING], 11)  # beside a wall types heading they stay, flagged
    assert {record["tag"] for record in records} == {"MT-03", "PC-01", "PS-01", "SL-01", "MW-1"}
    assert all(record["requires_review"] for record in records)


def test_numbered_keynotes_of_a_detail_page_are_not_wall_types_unless_the_row_says_rated_or_partition():
    def row(number, text, y):  # a tag cell with its description to the right, as in a legend
        return [{"text": number, "box": [20, y, 40, y + 17]}, {"text": text, "box": [60, y, 520, y + 17]}]

    lines = [*row("1", "T.O. MAT WASHER LED STRIP FIXTURE, 2\" RIGID INSULATION OVER 8\" CMU BLOCK WALL", 40),
             *row("11", "2 1/2\" METAL STUDS 0.050\" ALUMINUM COPING", 120),
             *row("2", "2 HOUR RATED PARTITION w/ 5/8\" TYPE X GWB", 200)]
    on_unflagged_page, _ = wp.extract_wall_types(BLANK, lines, 16, specified_only=True)
    assert [record["tag"] for record in on_unflagged_page] == ["2"]
    on_legend_page, _ = wp.extract_wall_types(BLANK, [*lines, HEADING], 16)  # on a wall types page the wording decides
    assert {record["tag"] for record in on_legend_page} >= {"2", "1"}


def test_a_detail_title_with_its_scale_is_not_a_wall_type():
    """Real rows of a door details sheet: "H1 HEAD DETAIL AT CMU WALL" printed with the detail's scale."""
    lines = _rows('H1 HEAD DETAIL AT CMU WALL 3" = 1' + "'" + '-0"', 'J2 JAMB DETAIL AT CMU WALL 3" = 1' + "'" + '-0"',
                  'A3 3 5/8" METAL STUD W/ (1) LAYER 5/8" TYPE X GWB')
    records, _ = wp.extract_wall_types(BLANK, lines, 30)
    assert [record["tag"] for record in records] == ["A3"]


def test_a_specification_sentence_is_not_a_wall_type():
    lines = _rows("MASONRY UNITS SHALL BE TYPE N-1 MEDIUM WEIGHT", 'A3 3 5/8" METAL STUD W/ (1) LAYER 5/8" TYPE X GWB')
    records, _ = wp.extract_wall_types(BLANK, [*lines, HEADING], 35)
    assert [record["tag"] for record in records] == ["A3"]


def test_gemini_rescan_accepts_only_definitions_quoted_from_source_text(monkeypatch):
    lines = [{"text": "2C 5/8-inch gypsum board on metal studs", "box": [0, 0, 200, 20]}]
    monkeypatch.setattr(wp.vp, "ask_gemini", lambda *args, **kwargs: ({"rows": [
        {"tag": "2C", "quote": "5/8-inch gypsum board on metal studs"},
        {"tag": "2C", "quote": "Moisture resistant board not printed here"},
        {"tag": "9Z", "quote": "5/8-inch gypsum board on metal studs"},
    ]}, {"calls": 1}))
    found, _ = wp.recheck_wall_types(BLANK, lines, 1)
    assert len(found) == 1 and found[0]["tag"] == "2C" and found[0]["requires_review"]
