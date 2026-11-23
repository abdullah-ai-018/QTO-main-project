"""Legend rows drawn as a small tag cell ("1", "2a") with the description beside and below it."""

from PIL import Image

from app.services.ai import wall_pipeline_providers as wp


def _line(text, x, y, width=None, height=22):
    return {"text": text, "box": [x, y, x + (width or 9 * len(text)), y + height]}


def _types(lines):
    found, _ = wp.extract_wall_types(Image.new("RGB", (10, 10)), lines, 1)
    return {item["tag"]: item for item in found}


LEGEND = [
    _line("1", 85, 100, 15, 28), _line("0 HOUR RATED PARTITION", 174, 100),
    _line("w/ ONE LAYER OF 5/8\" TYPE 'X' GWB ON 3 5/8\" METAL STUDS", 174, 125),
    _line("2a", 86, 220, 30, 28), _line("2 HOUR RATED PARTITION", 174, 222),
    _line("GA FILE: WP 1524", 174, 247), _line("FIRE TEST: UL R13660", 174, 272),
    _line("10", 83, 340, 30, 28), _line("3 HOUR RATED REINFORCED CONCRETE WALL", 174, 322),
    _line("WATERPROOFING MEMBRANE", 174, 347),
]


def test_bare_number_and_letter_cells_become_wall_types_with_their_rows():
    types = _types(LEGEND)
    assert {"1", "2A", "10"} <= set(types)
    assert "METAL STUDS" in types["1"]["description"] and "GA FILE: WP 1524" in types["2A"]["description"]
    assert types["10"]["description"].startswith("3 HOUR RATED REINFORCED CONCRETE WALL")  # printed above its cell
    assert "WP 1524" not in types["1"]["description"]  # the neighbouring entry stays out
    assert not types["2A"]["requires_review"]          # a rating and a fire test are a real specification


def test_category_comes_only_from_the_printed_materials():
    types = _types(LEGEND)
    assert types["1"]["category"] == "steel-stud drywall partition"
    assert types["10"]["category"] == "concrete wall"
    assert types["2A"]["category"] == "rated partition (construction not printed)"
    assert wp.wall_category("8\" CMU BLOCKS WALL") == "masonry (CMU) wall"
    assert wp.wall_category("STEEL FRAMED EXTERIOR WALL w/ 6\" METAL STUDS") == "steel-stud framed wall"
    assert wp.wall_category("3 HOUR RATED CMU WALL w/ 5/8\" GWB") == "mixed construction (masonry or concrete with drywall or studs)"
    assert wp.wall_category("SEE NOTE 4") is None


def test_a_note_number_beside_ordinary_text_is_not_a_wall_type():
    notes = [_line("1", 85, 100, 15, 28), _line("GENERAL CONTRACTOR TO VERIFY ALL DIMENSIONS", 174, 100),
             _line("7", 85, 200, 15, 28), _line("5/8\" GYPSUM BOARD EACH SIDE OF JOINTS AROUND FRAMES", 174, 200),
             _line("2 HOUR RATED PARTITION IS SHOWN ON A-401", 600, 400)]
    assert _types(notes) == {}


def test_numbers_that_are_not_cells_stay_out_even_beside_the_word_wall():
    lines = [_line("26", 85, 100, 20, 28), _line("OF 34", 130, 100), _line("WALL SCHEDULE", 300, 100)]
    assert _types(lines) == {}


def test_marking_floor_plans_during_processing_skips_other_pages_and_survives_one_failed_plan(monkeypatch, tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.core.db import Base
    from app.models import AiRun, Organization, PlanFile, Project, Sheet, WallPage
    from app.services.ai import llm, wall_workflow as wf

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    image = tmp_path / "page.png"
    Image.new("RGB", (20, 20), "white").save(image)
    with sessionmaker(engine, expire_on_commit=False)() as db:
        db.add_all([Organization(id="org", name="Org"), Project(id="p", org_id="org", name="P"),
                    PlanFile(id="f", project_id="p", filename="f.pdf", path="f.pdf", status="ready", page_count=3)])
        db.commit()
        planned = []
        for index, kind in enumerate(("floor_plan", "wall_schedule", "floor_plan")):
            sheet = Sheet(id=f"s{index}", project_id="p", file_id="f", page_index=index, image_path=str(image),
                          thumb_path=str(image), width=20, height=20, dpi=72)
            page = WallPage(sheet_id=sheet.id, classification={"kind": kind})
            db.add_all([sheet, page])
            planned.append((sheet, page))
        run = AiRun(id="r", project_id="p", file_id="f", kind=wf.CATALOG, result={})
        db.add(run)
        db.commit()

        marked = []

        def apply(_run, _db, sheet, page, _found, _usage):
            marked.append(sheet.id)
            page.detected_at = wf.now()
            _db.commit()

        failing = {"s2"}

        def locate(sheet_id):
            if sheet_id in failing:
                raise llm.AIError("Jev is temporarily unavailable.")
            return [], {"model": "test"}

        monkeypatch.setattr(wf, "_detect_inputs", lambda _db, sheet: (sheet.id,))
        monkeypatch.setattr(wf, "_locate", locate)
        monkeypatch.setattr(wf, "_apply_detections", apply)
        wf._mark_all_floor_plans(run, db, planned)

        assert marked == ["s0"]  # the schedule page is not a floor plan, and the failed plan keeps only its warning
        assert db.get(WallPage, "s0").detected_at is not None and db.get(WallPage, "s0").catalog_warning is None
        assert "could not be marked" in db.get(WallPage, "s2").catalog_warning
        marked.clear()
        failing.clear()
        wf._mark_all_floor_plans(run, db, planned)
        assert marked == ["s2"]  # a plan that was already marked is not paid for again


def test_a_use_group_key_listing_several_tags_is_not_a_wall_row():
    lines = [_line("F-1, H-3, H-5, M, S-1", 85, 100, 200, 28), _line("PARTITION", 400, 100)]
    assert _types(lines) == {}


def test_tightly_stacked_tag_cells_do_not_take_each_others_description_lines():
    lines = [_line("1", 85, 100, 15, 28), _line("0 HOUR RATED PARTITION w/ ONE LAYER OF 5/8\" GWB", 174, 100),
             _line("2a", 86, 146, 30, 28), _line("2 HOUR RATED PARTITION w/ TWO LAYERS OF 5/8\" GWB", 174, 146)]
    types = _types(lines)
    assert "TWO LAYERS" in types["2A"]["description"] and "ONE LAYER" not in types["2A"]["description"]
    assert "ONE LAYER" in types["1"]["description"] and "TWO LAYERS" not in types["1"]["description"]
