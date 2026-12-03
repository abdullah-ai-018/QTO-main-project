"""The automatic section check of the wall workflow: printed heights win, a measured height is labelled and checked by the
estimator, nonsense and unsure readings give no number, the project cap holds, a PDF's answer is stored once, and the
chatbot's line says the height was measured. The Gemini answer is always a stub; no real model is called."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from app.core import context_db
from app.core.auth import get_current_user
from app.core.config import settings
from app.core.db import get_db
from app.models import AiRun, PlanFile, SectionHeightResult, User
from app.routers import assistant as assistant_router
from app.services.ai import section_heights as sh
from app.services.ai import wall_workflow
from app.services.ai.assistant_traced import measured_note
from tests.test_section_heights import W, World, blank_image, line, never, stub, wall_section


def measured_answer(**changes):
    """A reading that measures 9 ft at 3/4" = 1'-0" (see test_section_heights for the arithmetic)."""
    answer = {"shows_wall": True, "top": "deck", "floor_y": 600, "top_y": 178.125, "scale": "", "confidence": 0.8,
              "reason": "wall meets the steel"}
    answer.update(changes)
    return answer


@pytest.fixture
def world():
    w = World()
    yield w
    w.db.close()
    w.context.close()


def run_check(world, ask, **kwargs):
    """The automatic check on the project's one plan, with the same arguments the workflow passes."""
    return sh.measure_wall_types(world.db, world.context, project_id="project", file_id="file", floor_sheet=world.plan,
                                 entries=kwargs.pop("entries", [{"tag": "A3", "description": "GWB partition"}]),
                                 ask=ask, load_image=blank_image, **kwargs)


# ---------- printed heights win ----------

def test_a_printed_height_wins_and_the_model_is_never_called(world):
    wall_section(world, extra=[line("9'-0\" CLG. HT.", 1600, 850)])
    report = run_check(world, ask=never)
    assert report == [{"tag": "A3", "action": "saved", "variants": 1}]
    row = world.db.query(SectionHeightResult).one()
    assert row.result["variants"][0]["method"] == "printed"
    assert row.result["usage"]["calls"] == 0


def test_level_marks_are_not_overridden_by_a_measurement(world):
    world.page("A-210", "BUILDING SECTIONS", [line("BUILDING SECTIONS", 100, 50), line("T.O. SLAB 71'-8\"", 100, 400),
                                              line("B.O. CEILING 79'-8\"", 100, 600), line("A3", 600, 600)])
    world.page("A-300", "WALL SECTIONS", [line("WALL SECTIONS", 100, 50), line("A3", 1500, 785), line("3/4\" = 1'-0\"", 1500, 1400)])
    report = run_check(world, ask=never)
    assert report[0]["action"] == "saved"
    variants = world.db.query(SectionHeightResult).one().result["variants"]
    assert variants and all(v["method"] == "computed" for v in variants)


# ---------- the measurement and its label ----------

def test_a_measured_height_is_labelled_for_the_estimator_to_check(world):
    wall_section(world)
    calls = []
    report = run_check(world, ask=stub(measured_answer(), calls))
    assert report == [{"tag": "A3", "action": "measured", "variants": 1}] and len(calls) == 1
    (variant,) = world.db.query(SectionHeightResult).one().result["variants"]
    assert variant["method"] == "measured" and variant["height_ft"] == pytest.approx(9.0, abs=0.001)
    assert variant["sheet"] == "A-300"
    assert "check it yourself" in variant["note"] and "check it yourself" in variant["label"]


@pytest.mark.parametrize("answer,printed_scale", [
    (measured_answer(top_y=600), "3/4\" = 1'-0\""),                       # top equals the floor: no wall
    (measured_answer(floor_y=1000, top_y=0), "1/8\" = 1'-0\""),          # 16 in at 1/8 in per ft: 128 ft
    (measured_answer(floor_y=600, top_y=590), "3/4\" = 1'-0\""),          # about 0.2 ft
    (measured_answer(floor_y=600, top_y=200, scale=""), None),           # the page prints no scale
])
def test_nonsense_results_give_no_number(world, answer, printed_scale):
    scale_line = [line(printed_scale, 1500, 1400)] if printed_scale else []  # no scale is printed on the page at all
    world.page("A-300", "WALL SECTIONS", [line("WALL SECTIONS", 100, 50), line("A3", 1500, 785), *scale_line])
    result = sh.find_section_heights(world.db, world.context, "project", world.plan, "A3", ask=stub(answer),
                                     load_image=blank_image)
    assert result["variants"] == []
    assert any("no measured height" in w for w in result["warnings"])


def test_low_confidence_gives_no_number_only_a_request_to_measure(world):
    wall_section(world)
    result = world.find(ask=stub(measured_answer(confidence=0.59)), load_image=blank_image)
    assert result["variants"] == []
    assert any("could not measure, please measure on the plan" in w for w in result["warnings"])


def test_a_confidence_of_0_6_is_enough(world):
    wall_section(world)
    (variant,) = world.find(ask=stub(measured_answer(confidence=0.6)), load_image=blank_image)["variants"]
    assert variant["method"] == "measured"


# ---------- the cap and the once-only answer ----------

def add_two_tags(world):
    world.page("A-300", "WALL SECTIONS", [line("WALL SECTIONS", 100, 50), line("A3", 1500, 785), line("B2", 1500, 900),
                                          line("3/4\" = 1'-0\"", 1500, 1400)])


def test_the_project_cap_stops_the_model_and_leaves_the_rest_for_later(world, monkeypatch):
    add_two_tags(world)
    monkeypatch.setattr(settings, "section_measure_project_cap", 1)
    calls = []
    entries = [{"tag": "A3", "description": "GWB"}, {"tag": "B2", "description": "GWB"}]
    report = run_check(world, ask=stub(measured_answer(), calls), entries=entries)
    assert [r["tag"] for r in report] == ["A3", "B2"]
    assert report[0]["action"] == "measured" and report[1]["action"] == "skipped"
    assert len(calls) == 1
    assert {row.tag for row in world.db.query(SectionHeightResult)} == {"A3"}   # B2 is not stored, so a later run measures it


def test_the_cap_counts_every_model_call_booked_for_the_project(world, monkeypatch):
    add_two_tags(world)
    monkeypatch.setattr(settings, "section_measure_project_cap", 6)
    world.db.add(AiRun(project_id="project", sheet_id=world.plan.id, kind="section_heights", status="done",
                       model="m", input_tokens=0, output_tokens=0, result={"calls": 6}))
    world.db.commit()
    calls = []
    report = run_check(world, ask=stub(measured_answer(), calls), entries=[{"tag": "A3", "description": "GWB"}])
    assert report[0]["action"] == "skipped" and calls == []


def test_a_pdf_answer_is_stored_once_and_never_asked_again(world):
    wall_section(world)
    calls = []
    run_check(world, ask=stub(measured_answer(), calls))
    again = run_check(world, ask=stub(measured_answer(), calls))
    assert again == [] and len(calls) == 1
    assert world.db.query(SectionHeightResult).count() == 1


def test_with_no_model_nothing_is_saved_so_a_later_run_can_measure(world):
    wall_section(world)
    assert run_check(world, ask=None) == []
    assert world.db.query(SectionHeightResult).count() == 0


def test_a_legend_that_states_the_height_is_not_checked(world):
    wall_section(world)
    report = run_check(world, ask=never, entries=[{"tag": "A3", "description": "GWB to deck"}])
    assert report == [{"tag": "A3", "action": "skipped", "why": "the legend states the height"}]
    assert world.db.query(SectionHeightResult).count() == 0


# ---------- the chatbot and the saved answer ----------

def test_the_chatbot_line_names_the_sheet_and_asks_for_a_check(world):
    wall_section(world)
    run_check(world, ask=stub(measured_answer()))
    note = measured_note(world.db, "project", ["A3"])
    assert "measured by the system from the section on sheet A-300" in note
    assert "Check it yourself on the floor plan" in note and "9'-0\"" in note
    assert measured_note(world.db, "project", ["Z9"]) == ""


def test_a_printed_height_gets_no_measured_line(world):
    wall_section(world, extra=[line("9'-0\" CLG. HT.", 1600, 850)])
    run_check(world, ask=never)
    assert measured_note(world.db, "project", ["A3"]) == ""


def test_an_answer_saved_on_one_floor_serves_the_whole_project(world):
    wall_section(world)
    run_check(world, ask=stub(measured_answer()))
    assert sh.project_answer(world.db, "project", "A3") is not None
    assert sh.wall_type_answers(world.db, "project")["a3"]["variants"][0]["method"] == "measured"  # keyed by tag_key


# ---------- the workflow step ----------

def test_the_workflow_step_does_nothing_without_a_gemini_key(world, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")
    floor = SimpleNamespace(classification={"kind": "floor_plan"})
    wall_section(world)
    monkeypatch.setattr(wall_workflow, "catalog", lambda db, sheet: [{"tag": "A3", "description": "GWB"}])
    calls = []
    monkeypatch.setattr(sh, "default_ask", stub(measured_answer(), calls))
    wall_workflow._measure_wall_heights(SimpleNamespace(project_id="project"), world.db,
                                        PlanFile(id="file", project_id="project"), [(world.plan, floor)])
    assert calls == [] and world.db.query(SectionHeightResult).count() == 0


def test_the_workflow_step_stores_the_answer_once(world, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "key")
    monkeypatch.setattr(settings, "ai_mock", False)
    monkeypatch.setattr(context_db, "init_context_database", lambda: True)
    monkeypatch.setattr(context_db, "ContextSessionLocal", world.context_session)
    monkeypatch.setattr(wall_workflow, "catalog", lambda db, sheet: [{"tag": "A3", "description": "GWB"}])
    monkeypatch.setattr(sh, "_open_page_image", blank_image)
    wall_section(world)
    calls = []
    monkeypatch.setattr(sh, "default_ask", stub(measured_answer(), calls))
    floor = SimpleNamespace(classification={"kind": "floor_plan"})
    plan = PlanFile(id="file", project_id="project")
    run = SimpleNamespace(project_id="project")
    wall_workflow._measure_wall_heights(run, world.db, plan, [(world.plan, floor)])
    wall_workflow._measure_wall_heights(run, world.db, plan, [(world.plan, floor)])
    assert len(calls) == 1
    assert world.db.query(SectionHeightResult).count() == 1
    assert world.db.query(SectionHeightResult).one().result["variants"][0]["method"] == "measured"


# ---------- the endpoints show the saved answers ----------

@pytest.fixture
def api(world, monkeypatch):
    user = User(id="editor", org_id="org", email="e@example.test", password_hash="x", role="owner")
    monkeypatch.setattr(assistant_router, "init_context_database", lambda: True)
    monkeypatch.setattr(assistant_router, "ContextSessionLocal", world.context_session)
    wall_section(world)
    run_check(world, ask=stub(measured_answer()))
    app = FastAPI()
    app.include_router(assistant_router.router)

    def app_db():
        with world.app_session() as db:
            yield db

    app.dependency_overrides[get_db] = app_db
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def test_a_floor_without_its_own_answer_shows_the_project_answer_labelled(api, world):
    other = world.page("A-102", "SECOND FLOOR PLAN", [line("A3", 500, 500)])
    body = api.get(f"/sheets/{other.id}/section-heights", params={"tag": "A3"}).json()
    assert body["cached"] is True and body["variants"][0]["method"] == "measured"
    assert "check it yourself" in body["variants"][0]["label"]


def test_the_floor_heights_list_carries_the_wall_types_saved_answers(api, world):
    body = api.get(f"/sheets/{world.plan.id}/heights").json()
    assert body["wall_types"][0]["tag"] == "A3"
    assert body["wall_types"][0]["variants"][0]["method"] == "measured"
