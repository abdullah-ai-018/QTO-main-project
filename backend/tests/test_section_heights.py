"""Wall type heights from the sections: printed, computed and measured variants, the page cap, the cache and auth.
No model is ever called: the Gemini answer is a stub."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import get_current_user
from app.core.context_db import ContextBase
from app.core.db import Base, get_db
from app.models import AiRun, Organization, PlanFile, Project, SectionHeightResult, Sheet, User
from app.routers import assistant as assistant_router
from app.services.ai import section_heights as sh
from app.services.ai.llm import AIError
from app.services.context import store

DPI = 100
W, H = 3000, 1600


def line(text, x=100, y=100):
    return {"text": text, "box": [x, y, x + 200, y + 30], "source": "pdf"}


A210 = [line("BUILDING SECTIONS", 100, 50), line("T.O. SLAB 71'-8\"", 100, 400), line("B.O. CEILING 79'-8\"", 100, 600),
        line("B.O. STEEL 80'-7 1/2\"", 100, 800), line("T.O. STEEL 81'-0\"", 100, 900), line("8'-0\"", 700, 500)]


class World:
    """A project with a plan and a few pages in the app database and the context database."""

    def __init__(self):
        self.app_engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        self.context_engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        Base.metadata.create_all(self.app_engine)
        ContextBase.metadata.create_all(self.context_engine)
        self.app_session = sessionmaker(bind=self.app_engine, expire_on_commit=False)
        self.context_session = sessionmaker(bind=self.context_engine, expire_on_commit=False)
        self.db, self.context = self.app_session(), self.context_session()
        self.db.add_all([Organization(id="org", name="Org"), Organization(id="other", name="Other"),
                         Project(id="project", org_id="org", name="Plans")])
        self.db.add(PlanFile(id="file", project_id="project", filename="plans.pdf", path="/p.pdf", status="ready",
                             page_count=0))
        store.ensure_document(self.context, document_id="file", project_id="project", filename="plans.pdf", page_count=0)
        self.count = 0
        self.plan = self.page("A-101", "FIRST FLOOR PLAN", [line("FIRST FLOOR PLAN"), line("A3", 500, 500)])

    def page(self, number, title, texts, *, references=(), entities=()):
        index = self.count
        self.count += 1
        sheet = Sheet(id=f"s{index}", project_id="project", file_id="file", page_index=index, number=number, title=title,
                      image_path="x.png", thumb_path="t.png", width=W, height=H, dpi=DPI)
        self.db.add(sheet)
        store.save_page_context(self.context, document_id="file", page_id=sheet.id, page_number=index + 1,
                                sheet_number=number, title=title, width=W, height=H, dpi=DPI, texts=texts,
                                references=list(references), entities=list(entities), image_path="x.png")
        self.db.commit()
        self.context.commit()
        return sheet

    def find(self, tag="A3", ask=None, **kwargs):
        return sh.find_section_heights(self.db, self.context, "project", self.plan, tag, ask=ask, **kwargs)


@pytest.fixture
def world():
    w = World()
    yield w
    w.db.close()
    w.context.close()


def never(*_):
    raise AssertionError("the model must not be called")


def blank_image(page):
    return Image.new("RGB", (W, H), "white")


def stub(answer, calls=None):
    def ask(system, prompt, schema, images):
        if calls is not None:
            calls.append((prompt, images))
        return answer, {"model": "gemini-small", "input_tokens": 1000, "output_tokens": 50, "calls": 1}
    return ask


def wall_section(world, title="WALL SECTIONS", extra=(), number="A-300"):
    return world.page(number, title, [line(title, 100, 50), line("A3", 1500, 785), line("3/4\" = 1'-0\"", 1500, 1400),
                                      *extra])


# ---------- printed and computed, no model ----------

def test_building_section_level_marks_give_computed_variants_and_the_printed_clear_height_joins_one(world):
    clear = {"kind": "clear_height", "value": "8'-0\"", "box": [700, 500, 730, 560],
             "metadata": {"room": "OFFICE"}}
    world.page("A-210", "BUILDING SECTIONS", [*A210, line("A3", 600, 600)], entities=[clear])
    store.save_page_context(world.context, document_id="file", page_id=world.plan.id, page_number=1, sheet_number="A-101",
                            title="FIRST FLOOR PLAN", width=W, height=H, dpi=DPI, texts=[line("A3")],
                            references=[{"kind": "section_reference", "target_sheet_number": "A-210", "label": "1/A-210"}])
    world.context.commit()
    result = world.find(ask=never)
    by_top = {v["top"]: v for v in result["variants"]}
    assert set(by_top) == {"ceiling", "deck"}
    assert by_top["ceiling"]["height_ft"] == pytest.approx(8.0)
    assert by_top["ceiling"]["method"] == "printed"          # the 8'-0" dimension is printed, the levels agree
    assert [s["method"] for s in by_top["ceiling"]["sources"]] == ["printed", "computed"]
    assert by_top["deck"]["height_ft"] == pytest.approx(80.625 - 71 - 8 / 12 + 0.0, abs=0.01)  # 8'-11 1/2"
    assert by_top["deck"]["method"] == "computed" and "T.O. SLAB 71'-8\"" in by_top["deck"]["note"]
    assert "computed" in by_top["deck"]["label"]
    assert by_top["deck"]["sheet"] == "A-210" and by_top["deck"]["page"] == 2
    assert result["usage"]["calls"] == 0


def test_top_of_steel_is_not_a_wall_top(world):
    marks = sh.level_marks([{"text": t, "box": None} for t in ("T.O. SLAB 71'-8\"", "T.O. STEEL 90'-0\"")])
    assert [m["kind"] for m in marks] == ["floor"]


def test_a_level_value_printed_on_the_next_line_is_read():
    lines = [{"text": "B.O. CEILING", "box": [0, 0, 100, 20]}, {"text": "79'-8\"", "box": [110, 0, 160, 20]}]
    assert sh.level_marks(lines) == [{"kind": "ceiling", "text": "B.O. CEILING 79'-8\"", "feet": pytest.approx(79 + 8 / 12)}]


def test_printed_heights_beside_the_tag_are_variants_and_far_ones_are_not(world):
    wall_section(world, extra=[line("9'-0\" CLG. HT.", 1600, 850), line("4'-0\" A.F.F.", 1400, 900),
                               line("FLOOR TO DECK 12'-6\"", 1700, 700), line("14'-0\" CLG.", 100, 1500)])
    result = world.find(ask=never)
    got = {(v["top"], v["height_ft"], v["method"]) for v in result["variants"]}
    assert got == {("ceiling", 9.0, "printed"), ("partial", 4.0, "printed"), ("deck", 12.5, "printed")}
    assert all(v["page"] == 2 for v in result["variants"])
    assert "printed" in {v["label"].rsplit(", ", 1)[-1].split()[0] for v in result["variants"]}


def test_a_high_wall_note_is_a_partial_height(world):
    wall_section(world, extra=[line("4'-0\" HIGH WALL", 1500, 900)])
    (variant,) = world.find(ask=never)["variants"]
    assert (variant["top"], variant["height_ft"]) == ("partial", 4.0)


def test_the_same_height_on_two_pages_is_one_variant_with_both_sources(world):
    wall_section(world, extra=[line("9'-0\" CLG. HT.", 1600, 850)])
    wall_section(world, "WALL SECTIONS", extra=[line("9'-0\" CLG. HT.", 1600, 850)], number="A-301")
    (variant,) = world.find(ask=never)["variants"]
    assert {(s["sheet"]) for s in variant["sources"]} == {"A-300", "A-301"}


# ---------- the model, only when needed ----------

def test_a_page_with_the_tag_and_no_printed_height_asks_the_model_once_and_the_height_is_measured(world):
    wall_section(world)
    calls = []
    # crop = full page height 1600 px, so 421.875 of 1000 is 675 px = 6.75 in of paper = 9 ft at 3/4" = 1'-0"
    answer = {"shows_wall": True, "top": "deck", "floor_y": 600, "top_y": 178.125, "scale": "", "confidence": 0.7,
              "reason": "wall meets the steel"}
    result = world.find(ask=stub(answer, calls), load_image=blank_image)
    assert len(calls) == 1 and len(calls[0][1]) == 1
    (variant,) = result["variants"]
    assert variant["method"] == "measured" and variant["top"] == "deck"
    assert variant["height_ft"] == pytest.approx(9.0, abs=0.001)
    assert variant["confidence"] == 0.7
    assert "measured by the system from the drawing; check it yourself" in variant["label"]
    assert result["usage"] == {"model": "gemini-small", "input_tokens": 1000, "output_tokens": 50, "calls": 1}


def test_the_crop_sent_is_at_most_1600_pixels_on_its_long_side(world):
    wall_section(world)
    seen = {}

    def ask(system, prompt, schema, images):
        import io
        seen["size"] = Image.open(io.BytesIO(images[0])).size
        return {"shows_wall": False, "top": "unknown", "floor_y": 0, "top_y": 0, "scale": "", "confidence": 0,
                "reason": ""}, {"model": "m", "calls": 1, "input_tokens": 1, "output_tokens": 1}

    world.find(ask=ask, load_image=lambda page: Image.new("RGB", (6000, 4000), "white"))
    assert max(seen["size"]) <= sh.CROP_LONG_SIDE


def test_the_models_scale_is_used_only_when_the_page_prints_none(world):
    world.page("A-300", "WALL SECTIONS", [line("WALL SECTIONS", 100, 50), line("A3", 1500, 785)])
    answer = {"shows_wall": True, "top": "ceiling", "floor_y": 600, "top_y": 178.125, "scale": "3/4\" = 1'-0\"",
              "confidence": 0.7, "reason": ""}
    (variant,) = world.find(ask=stub(answer), load_image=blank_image)["variants"]
    assert variant["height_ft"] == pytest.approx(9.0, abs=0.001)


@pytest.mark.parametrize("answer,warning", [
    ({"shows_wall": True, "top": "deck", "floor_y": 300, "top_y": 600, "scale": "", "confidence": 0.9}, "not usable"),
    ({"shows_wall": True, "top": "deck", "floor_y": 400, "top_y": 390, "scale": "", "confidence": 0.9}, "believable"),
    ({"shows_wall": True, "top": "unknown", "floor_y": 600, "top_y": 200, "scale": "", "confidence": 0.9}, "tell where"),
    ({"shows_wall": False, "top": "deck", "floor_y": 600, "top_y": 200, "scale": "", "confidence": 0.9}, "did not see"),
    ({}, "tell where"),
    ({"shows_wall": True, "top": "deck", "floor_y": "low", "top_y": 100, "scale": "", "confidence": 0.9}, "not usable"),
])
def test_a_nonsense_answer_gives_no_variant_only_a_warning(world, answer, warning):
    wall_section(world)
    result = world.find(ask=stub(answer), load_image=blank_image)
    assert result["variants"] == []
    assert any(warning in w for w in result["warnings"])


def test_a_huge_height_at_a_small_scale_is_rejected(world):
    world.page("A-300", "WALL SECTIONS", [line("A3", 1500, 785), line("1/8\" = 1'-0\"", 1500, 1400)])
    answer = {"shows_wall": True, "top": "deck", "floor_y": 1000, "top_y": 0, "scale": "", "confidence": 0.9}
    assert world.find(ask=stub(answer), load_image=blank_image)["variants"] == []   # 16 in / (1/8) = 128 ft


def test_without_any_scale_nothing_is_measured(world):
    world.page("A-300", "WALL SECTIONS", [line("A3", 1500, 785)])
    answer = {"shows_wall": True, "top": "deck", "floor_y": 600, "top_y": 200, "scale": "", "confidence": 0.9}
    result = world.find(ask=stub(answer), load_image=blank_image)
    assert result["variants"] == [] and any("scale" in w for w in result["warnings"])


def test_a_model_error_is_a_warning_and_its_usage_is_still_counted(world):
    wall_section(world)

    def ask(*_):
        error = AIError("Gemini is down")
        error.usage = {"model": "gemini-small", "input_tokens": 700, "output_tokens": 0, "calls": 1}
        raise error

    result = world.find(ask=ask, load_image=blank_image)
    assert result["variants"] == [] and result["usage"]["input_tokens"] == 700 and result["usage"]["calls"] == 1
    assert any("could not measure" in w for w in result["warnings"])


def test_no_model_when_a_printed_number_exists_or_the_tag_is_not_on_the_page_or_ask_is_off(world):
    wall_section(world, extra=[line("9'-0\" CLG. HT.", 1600, 850)])
    world.page("A-210", "BUILDING SECTIONS", A210)           # no tag on it
    result = world.find(ask=never, load_image=blank_image)
    assert result["usage"]["calls"] == 0 and result["variants"]
    plain = World()
    wall = plain.page("A-300", "WALL SECTIONS", [line("A3", 1500, 785)])
    out = plain.find(ask=None)
    assert out["variants"] == [] and any("model was not used" in w for w in out["warnings"]) and wall


# ---------- nothing is better than a wrong number ----------

STOREY = [{"kind": "floor_height", "value": "9'-7\"", "box": [10, 10, 20, 40],
           "metadata": {"from_level": "FIRST FLOOR", "to_level": "SECOND FLOOR"}}]


def test_an_overall_building_height_is_never_the_height_of_a_partition(world):
    overall = {"kind": "clear_height", "value": "40'-0\"", "box": [1600, 700, 1630, 800],
               "metadata": {"room": "PROPOSED BUILDING", "from_level": "SECOND FLOOR", "to_level": "THIRD FLOOR"}}
    unnamed = {"kind": "clear_height", "value": "40'-0\"", "box": [1600, 700, 1630, 800], "metadata": {"room": ""}}
    world.page("A-300", "BUILDING SECTIONS", [line("A3", 1500, 785), line("OVERALL HEIGHT 40'-0\" CLG.", 1600, 820)],
               entities=[overall])
    world.page("A-301", "BUILDING SECTIONS", [line("A3", 1500, 785)], entities=[*STOREY, unnamed])
    result = world.find(ask=None)
    assert result["variants"] == []
    assert result["warnings"][0].startswith("No height could be tied to wall type A3")
    assert any("40'-0\" was left out" in w and "9'-7\"" in w for w in result["warnings"])


def test_a_section_that_does_not_name_the_wall_gives_nothing(world):
    world.page("A-210", "BUILDING SECTIONS", A210)
    result = world.find(ask=never)
    assert result["variants"] == [] and any("does not name wall type A3" in w for w in result["warnings"])


def test_an_exterior_detail_is_not_read_for_an_interior_partition(world):
    world.page("A-500", "STOREFRONT DETAILS", [line("STOREFRONT DETAILS", 1500, 700), line("A3", 1500, 785),
                                               line("9'-0\" CLG. HT.", 1600, 850)])
    result = world.find(ask=never)
    assert result["variants"] == [] and any("exterior detail" in w for w in result["warnings"])


def test_a_bare_letter_on_a_section_is_not_the_wall_type(world):
    world.page("A-300", "WALL SECTIONS", [line("WALL SECTIONS", 100, 50), line("C", 1500, 785),
                                          line("9'-0\" CLG. HT.", 1600, 850)])
    result = world.find(tag="C", ask=never)
    assert result["variants"] == [] and any("WALL TYPE C" in w for w in result["warnings"])


def test_the_model_is_asked_at_most_once_however_many_sections_show_the_wall(world):
    for n in range(3):
        wall_section(world, number=f"A-3{n}0")
    calls = []
    answer = {"shows_wall": True, "top": "deck", "floor_y": 600, "top_y": 178.125, "scale": "", "confidence": 0.7,
              "reason": "r"}
    result = world.find(ask=stub(answer, calls), load_image=blank_image)
    assert len(calls) == 1 and result["usage"]["calls"] == 1
    # The first measured page already showed the wall, so the others are listed but no second call is spent on them.
    assert any("Also showing the wall" in w for w in result["warnings"])


# ---------- choosing pages ----------

def test_at_most_three_pages_are_looked_at_and_the_linked_one_comes_first(world):
    for n in range(5):
        world.page(f"A-4{n}0", "BUILDING SECTIONS", [line("T.O. SLAB 71'-8\"", 100, 400), line("B.O. CEILING 79'-8\"", 100, 600)])
    linked = world.page("A-999", "SECTIONS", A210)
    store.save_page_context(world.context, document_id="file", page_id=world.plan.id, page_number=1, sheet_number="A-101",
                            title="FIRST FLOOR PLAN", width=W, height=H, dpi=DPI, texts=[line("A3")],
                            references=[{"kind": "section_reference", "target_sheet_number": "A-999", "label": "2/A-999"}])
    world.context.commit()
    result = world.find(ask=never)
    assert len(result["pages"]) == sh.MAX_PAGES == 3
    assert result["pages"][0]["sheet"] == linked.number
    assert "section marker" in result["pages"][0]["reason"]


def test_a_page_naming_the_tag_near_a_detail_title_is_a_candidate_but_a_plain_page_is_not(world):
    world.page("A-500", "MISC", [line("NOTES"), line("A3 is gypsum")])
    detail = world.page("A-501", "DETAILS", [line("TYPICAL DETAIL", 200, 100), line("A3", 400, 300)])
    pages = [p["page"].sheet_number for p in sh.candidate_pages(world.db, world.context, "project", world.plan, "A3")]
    assert pages == [detail.number]


def test_the_plan_itself_is_never_a_candidate(world):
    assert sh.candidate_pages(world.db, world.context, "project", world.plan, "A3") == []
    assert any("No section" in w for w in world.find(ask=never)["warnings"])


def test_tag_matching_does_not_confuse_a3_with_a_sheet_number():
    pattern = sh._tag_pattern("A3")
    assert pattern.search("WALL TYPE A3") and pattern.search("A-3") and not pattern.search("A-301")
    assert not pattern.search("A30")
    assert sh._tag_pattern("2").search("TYPE 2") and not sh._tag_pattern("2").search("12 ROOMS")
    for tag in ("2", "C"):  # also a grid or detail bubble: the line must say it is a wall type
        assert not sh._tag_pattern(tag).search(tag)
        assert sh._tag_pattern(tag).search(f"WALL TYPE {tag}") and sh._tag_pattern(tag).search(f"PARTITION TYPE '{tag}'")
        assert not sh._tag_pattern(tag).search(f"TYPE {tag}X")


def test_feet_and_inches_are_printed_the_way_a_drawing_does():
    assert sh.feet_inches(8.0) == "8'-0\"" and sh.feet_inches(8 + 11.5 / 12) == "8'-11 1/2\""


# ---------- the endpoint ----------

@pytest.fixture
def api(world, monkeypatch):
    user = User(id="editor", org_id="org", email="e@example.test", password_hash="x", role="owner")
    monkeypatch.setattr(assistant_router, "init_context_database", lambda: True)
    monkeypatch.setattr(assistant_router, "ContextSessionLocal", world.context_session)
    calls = []
    answer = {"shows_wall": True, "top": "deck", "floor_y": 600, "top_y": 178.125, "scale": "", "confidence": 0.7,
              "reason": "r"}
    monkeypatch.setattr(sh, "default_ask", stub(answer, calls))
    monkeypatch.setattr(sh, "_open_page_image", blank_image)
    app = FastAPI()
    app.include_router(assistant_router.router)

    def app_db():
        with world.app_session() as db:
            yield db

    app.dependency_overrides[get_db] = app_db
    app.dependency_overrides[get_current_user] = lambda: user
    wall_section(world)
    return type("Api", (), {"app": app, "client": TestClient(app), "user": user, "calls": calls, "world": world})


def test_post_runs_once_books_the_cost_and_a_second_post_comes_from_the_saved_answer(api):
    url = f"/sheets/{api.world.plan.id}/section-heights"
    first = api.client.post(url, json={"tag": "a3"})
    assert first.status_code == 200 and first.json()["cached"] is False
    body = first.json()
    assert body["tag"] == "A3" and body["variants"][0]["method"] == "measured"
    assert len(api.calls) == 1
    with api.world.app_session() as db:
        runs = db.query(AiRun).filter_by(kind="section_heights").all()
        assert len(runs) == 1 and runs[0].input_tokens == 1000 and runs[0].sheet_id == api.world.plan.id
        assert db.query(SectionHeightResult).count() == 1
    second = api.client.post(url, json={"tag": "A3"})
    assert second.json()["cached"] is True and second.json()["variants"] == body["variants"]
    assert len(api.calls) == 1
    with api.world.app_session() as db:
        assert db.query(AiRun).filter_by(kind="section_heights").count() == 1
    assert api.client.get(url, params={"tag": "A3"}).json()["cached"] is True
    assert len(api.calls) == 1


def test_an_answer_saved_by_older_rules_is_not_served(api):
    url = f"/sheets/{api.world.plan.id}/section-heights"
    api.client.post(url, json={"tag": "A3"})
    with api.world.app_session() as db:
        row = db.query(SectionHeightResult).one()
        row.result = {**row.result, "version": sh.LOGIC_VERSION - 1}
        db.commit()
    assert api.client.get(url, params={"tag": "A3"}).json()["variants"] == []
    assert api.client.post(url, json={"tag": "A3"}).json()["cached"] is False
    assert len(api.calls) == 2


def test_refresh_and_a_changed_page_set_run_again(api):
    url = f"/sheets/{api.world.plan.id}/section-heights"
    api.client.post(url, json={"tag": "A3"})
    api.client.post(url, json={"tag": "A3", "refresh": True})
    assert len(api.calls) == 2
    api.world.page("A-900", "OTHER", [line("x")])               # a page was added to the set
    assert api.client.post(url, json={"tag": "A3"}).json()["cached"] is False
    assert len(api.calls) == 3
    with api.world.app_session() as db:
        assert db.query(SectionHeightResult).count() == 1       # one row per sheet and tag, updated in place


def test_a_read_before_any_run_is_empty_and_makes_no_call(api):
    body = api.client.get(f"/sheets/{api.world.plan.id}/section-heights", params={"tag": "A3"}).json()
    assert body["variants"] == [] and body["cached"] is False and api.calls == []


def test_low_wall_uses_its_numbered_elevation_and_does_not_cache_height_for_the_wall_type(api, monkeypatch):
    api.world.page("A-501", "INTERIOR ELEVATIONS", [
        line("3 INTERIOR ELEVATION", 1000, 1300),
        line("1/2\" = 1'-0\"", 1000, 1340), line("2'-0\"", 1000, 800),
    ])
    calls = []
    answer = {"shows_wall": True, "top": "partial", "floor_y": 600, "top_y": 530,
              "scale": "", "dimension": "2'-0\"", "confidence": .9, "reason": "Solid portion above glass."}
    monkeypatch.setattr(sh, "default_ask", stub(answer, calls))
    url = f"/sheets/{api.world.plan.id}/section-heights"
    reply = api.client.post(url, json={"tag": "A3", "trace_points": [[500, 500], [900, 500]],
                                       "section_reference": "3/A-501"})
    assert reply.status_code == 200, reply.text
    data = reply.json()
    assert data["variants"][0]["height_ft"] == 2
    assert data["variants"][0]["method"] == "printed"
    assert data["variants"][0]["label"] == "3/A-501"
    assert len(calls) == 1 and "exclude that segment" in calls[0][0]
    with api.world.app_session() as db:
        assert db.query(SectionHeightResult).count() == 0
        assert db.query(AiRun).filter_by(kind="section_heights").count() == 1
    assert api.client.get(url, params={"tag": "A3"}).json()["variants"] == []
    # Unknown view number must not send another model request for a different elevation.
    missing = api.client.post(url, json={"tag": "A3", "trace_points": [[500, 500], [900, 500]],
                                         "section_reference": "4/A-501"}).json()
    assert not missing["variants"] and missing["warnings"] and len(calls) == 1


def test_low_wall_rejects_malformed_points_before_model_calls(api):
    url = f"/sheets/{api.world.plan.id}/section-heights"
    reply = api.client.post(url, json={"tag": "A3", "trace_points": [[0, 0], [1]]})
    assert reply.status_code == 422 and api.calls == []


def test_low_wall_callout_linking_rejects_competing_nearby_references(world):
    from shapely.geometry import LineString

    store.save_page_context(world.context, document_id="file", page_id=world.plan.id, page_number=1,
                            sheet_number="A-101", title="FIRST FLOOR PLAN", width=W, height=H, dpi=DPI,
                            references=[
                                {"kind": "section_reference", "target_sheet_number": "A-501",
                                 "label": "3/A-501", "box": [500, 500, 520, 520]},
                                {"kind": "section_reference", "target_sheet_number": "A-501",
                                 "label": "4/A-501", "box": [600, 500, 620, 520]},
                            ])
    world.context.commit()
    trace = LineString([[400, 500], [800, 500]])
    assert sh._linked_low_wall_view(world.context, world.plan, trace) is None
    assert sh._linked_low_wall_view(world.context, world.plan, LineString([[500, 500], [520, 500]])) == ("3", "a501")


def test_low_wall_measurement_accepts_a_solid_portion_under_three_feet():
    answer = {"top": "partial", "floor_y": 700, "top_y": 600, "confidence": .9}
    variant, warning = sh._checked_measure(answer, 1000, 100, .5, low_wall=True)
    assert not warning and variant["height_ft"] == 2


def test_the_budget_stops_the_model_but_not_the_printed_numbers(api, monkeypatch):
    from app.services.ai import qto_assistant

    monkeypatch.setattr(qto_assistant, "_budget_used", lambda db, user: True)
    body = api.client.post(f"/sheets/{api.world.plan.id}/section-heights", json={"tag": "A3"}).json()
    assert api.calls == [] and any("budget" in w for w in body["warnings"])


def test_auth_viewer_and_other_company(api):
    url = f"/sheets/{api.world.plan.id}/section-heights"
    viewer = User(id="v", org_id="org", email="v@example.test", password_hash="x", role="viewer")
    api.app.dependency_overrides[get_current_user] = lambda: viewer
    assert api.client.post(url, json={"tag": "A3"}).status_code == 403
    assert api.client.get(url, params={"tag": "A3"}).status_code == 200      # a viewer may read
    stranger = User(id="x", org_id="other", email="x@example.test", password_hash="x", role="owner")
    api.app.dependency_overrides[get_current_user] = lambda: stranger
    assert api.client.post(url, json={"tag": "A3"}).status_code == 404
    assert api.calls == []
