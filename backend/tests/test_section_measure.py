"""The section measurement is asked for one wall type at a time, by an editor, from the endpoint. The wall analysis never
calls the model for heights, and a measured height is labelled for the estimator to check and is written to no wall
until the estimator chooses it. The Gemini answer is always a stub; no real model is called."""

import inspect

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.auth import get_current_user
from app.core.db import get_db
from app.models import AiRun, Classification, TakeoffItem, User
from app.routers import assistant as assistant_router
from app.services.ai import section_heights as sh
from app.services.ai import wall_workflow
from app.services.ai.assistant_traced import measured_note
from tests.test_section_heights import World, blank_image, line, never, stub, wall_section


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


@pytest.fixture
def api(world, monkeypatch):
    user = User(id="editor", org_id="org", email="e@example.test", password_hash="x", role="owner")
    monkeypatch.setattr(assistant_router, "init_context_database", lambda: True)
    monkeypatch.setattr(assistant_router, "ContextSessionLocal", world.context_session)
    monkeypatch.setattr(sh, "default_ask", stub(measured_answer()))
    monkeypatch.setattr(sh, "_open_page_image", blank_image)
    app = FastAPI()
    app.include_router(assistant_router.router)

    def app_db():
        with world.app_session() as db:
            yield db

    app.dependency_overrides[get_db] = app_db
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def save_measured(world, tag="A3"):
    """What the endpoint saves for one wall type, measured with the stub."""
    result = world.find(tag, ask=stub(measured_answer()), load_image=blank_image)
    sh.save_result(world.db, world.plan, tag, result, sh.context_stamp(world.context, world.db, "project"), None)
    return result


def traced_wall(world, tag="A3"):
    cls = Classification(id="c-" + tag, project_id="project", name=tag, kind="linear", color="#16a34a", tag=tag,
                         source="ai")
    item = TakeoffItem(id="i-" + tag, sheet_id=world.plan.id, classification_id=cls.id, kind="linear",
                       points=[[0, 0], [100, 0]], quantity=100.0, evidence={})
    world.db.add_all([cls, item])
    world.db.commit()
    return item


# ---------- the wall analysis never measures ----------

def test_the_wall_analysis_has_no_measurement_step_and_no_model_call_for_heights():
    assert not hasattr(wall_workflow, "_measure_wall_heights")
    assert not hasattr(sh, "measure_wall_types")
    assert "default_ask" not in inspect.getsource(wall_workflow)
    assert "section_heights" not in inspect.getsource(wall_workflow)


# ---------- the endpoint: one wall type, one call, booked ----------

def test_the_endpoint_measures_one_wall_type_with_one_call_and_books_it(api, world):
    wall_section(world)
    body = api.post(f"/sheets/{world.plan.id}/section-heights", json={"tag": "A3"}).json()
    (variant,) = body["variants"]
    assert variant["method"] == "measured" and variant["sheet"] == "A-300"
    assert "check it yourself" in variant["label"]
    assert body["usage"]["calls"] == 1
    assert world.db.query(AiRun).filter_by(kind="section_heights").one().result["calls"] == 1


def test_a_measurement_is_written_to_no_wall_until_the_estimator_chooses_it(api, world):
    wall_section(world)
    item = traced_wall(world)
    api.post(f"/sheets/{world.plan.id}/section-heights", json={"tag": "A3"})
    world.db.refresh(item)
    world.db.refresh(world.plan)
    assert item.evidence == {}                      # no parts, no height saved on the traced wall
    assert world.plan.wall_height_ft is None        # the floor's saved height is untouched


# ---------- the chatbot line and the saved answers ----------

def test_the_chatbot_line_names_the_sheet_and_asks_for_a_check(world):
    wall_section(world)
    save_measured(world)
    note = measured_note(world.db, "project", ["A3"])
    assert "measured by the system from the section on sheet A-300" in note
    assert "Check it yourself on the floor plan" in note and "9'-0\"" in note
    assert measured_note(world.db, "project", ["Z9"]) == ""


def test_a_printed_height_gets_no_measured_line(world):
    wall_section(world, extra=[line("9'-0\" CLG. HT.", 1600, 850)])
    save_measured(world)
    assert measured_note(world.db, "project", ["A3"]) == ""


def test_an_answer_saved_on_one_floor_serves_the_whole_project(world):
    wall_section(world)
    save_measured(world)
    assert sh.project_answer(world.db, "project", "A3") is not None
    assert sh.wall_type_answers(world.db, "project")["a3"]["variants"][0]["method"] == "measured"


def test_a_floor_without_its_own_answer_shows_the_project_answer_labelled(api, world):
    wall_section(world)
    save_measured(world)
    other = world.page("A-102", "SECOND FLOOR PLAN", [line("A3", 500, 500)])
    body = api.get(f"/sheets/{other.id}/section-heights", params={"tag": "A3"}).json()
    assert body["cached"] is True and body["variants"][0]["method"] == "measured"
    assert "check it yourself" in body["variants"][0]["label"]


def test_the_floor_heights_list_carries_the_wall_types_saved_answers(api, world):
    wall_section(world)
    save_measured(world)
    body = api.get(f"/sheets/{world.plan.id}/heights").json()
    assert body["wall_types"][0]["tag"] == "A3"
    assert body["wall_types"][0]["variants"][0]["method"] == "measured"


def test_the_model_is_not_called_for_a_printed_height(world):
    wall_section(world, extra=[line("9'-0\" CLG. HT.", 1600, 850)])
    result = world.find("A3", ask=never)
    assert result["usage"]["calls"] == 0


# ---------- the sections the estimator names ----------

def test_named_sections_are_measured_with_a_statement_and_saved_for_the_chatbot(api, world):
    wall_section(world, number="A-501")
    wall_section(world, number="A-502", title="WALL SECTIONS 2")
    body = api.post(f"/sheets/{world.plan.id}/section-heights",
                    json={"tag": "A3", "sections": ["A-501", "A 502"]}).json()
    assert body["sections"] == ["A-501", "A 502"]
    assert len(body["statements"]) == 2 and "accuracy 80%" in body["statements"][0]
    assert {page["sheet"] for page in body["pages"]} == {"A-501", "A-502"}
    assert any(v["method"] == "measured" for v in body["variants"])
    # the same answer is what the saved wall type shows, which the chatbot reads
    saved = api.get(f"/sheets/{world.plan.id}/section-heights", params={"tag": "A3"}).json()
    assert any(v["method"] == "measured" for v in saved["variants"])
    # and the project-wide wall type answer that the chatbot reads carries the measured height
    answers = sh.wall_type_answers(world.db, "project")
    assert any(v["method"] == "measured" for v in answers[sh.tag_key("A3")]["variants"])


def test_an_unknown_section_name_is_said_plainly_and_measures_nothing(api, world):
    wall_section(world, number="A-501")
    body = api.post(f"/sheets/{world.plan.id}/section-heights", json={"tag": "A3", "sections": ["Z-999"]}).json()
    assert body["variants"] == [] and body["pages"] == []
    assert "No sheet of this set has one of those names" in body["warnings"][0]


def test_a_point_given_for_a_named_section_is_where_the_crop_is_taken(world, monkeypatch):
    wall_section(world, number="A-501")
    seen = []
    real_crop = sh._crop
    monkeypatch.setattr(sh, "_crop", lambda image, page, anchor: (seen.append(anchor), real_crop(image, page, anchor))[1])
    result = sh.find_named_sections(world.db, world.context, "project", world.plan, "A3", ["A-501"],
                                    ask=stub(measured_answer()), load_image=blank_image, points={"A-501": [1500, 785]})
    assert seen and seen[0] == [1500, 785, 1500, 785]
    assert any(v["method"] == "measured" for v in result["variants"])


def test_a_named_section_is_found_by_its_printed_number_in_any_spacing(api, world):
    cut = wall_section(world, number="A-501")
    found = api.get(f"/sheets/{world.plan.id}/named-section", params={"name": "a 501"}).json()
    assert found["id"] == cut.id and found["number"] == "A-501"
    assert api.get(f"/sheets/{world.plan.id}/named-section", params={"name": "Z-999"}).status_code == 404
