"""What the chatbot says about heights, from the saved context only (no model): every height printed for the floor the
question names, each wall type's own height with its source, the measure action for an editor when a wall type has no
height, and a saved split height in the answer. The Gemini answer is never needed: the tests stub the model to fail."""

from types import SimpleNamespace

import pytest

from app.models import Classification, TakeoffItem, WallPage
from app.services.ai import assistant_retrieval as retrieval
from app.services.ai import qto_assistant
from app.services.ai import section_heights as sh
from app.services.ai.assistant_traced import height_block
from tests.test_floor_heights import storey
from tests.test_section_heights import World, blank_image, line, never, stub, wall_section

QUESTION_3 = "What is the height of the third floor plan?"


def legend(world, *rows):
    """The wall types the legend of the plan prints, as the catalog reads them."""
    entries = [{"tag": tag, "description": text, "sheet_id": world.plan.id, "page_number": 1, "file_id": "file",
                "legend_row": True, "requires_review": False} for tag, text in rows]
    world.db.add(WallPage(sheet_id=world.plan.id, catalog_stage="ready", wall_types=entries))
    world.db.commit()


def block(world, question, tags, *, editor=False, sheet_id=None):
    return height_block(world.db, world.context, "project", question, tags, sheet_id=sheet_id, editor=editor)


def traced(world, tag, parts, quantity=100.0):
    cls = Classification(id="c-" + tag, project_id="project", name=tag, kind="linear", color="#16a34a", tag=tag,
                         source="ai")
    item = TakeoffItem(id="i-" + tag + str(len(parts)), sheet_id=world.plan.id, classification_id=cls.id, kind="linear",
                       points=[[0, 0], [100, 0]], quantity=quantity, evidence={"parts": parts} if parts else {})
    world.db.add_all([cls, item])
    world.db.commit()


def share(share_, feet):
    return {"share": share_, "height_ft": feet, "height_label": "", "source": "estimator"}


@pytest.fixture
def world():
    w = World()
    yield w
    w.db.close()
    w.context.close()


# ---------- every floor height of the floor asked about ----------

def test_every_printed_height_of_the_named_floor_is_listed(world):
    world.page("A-300", "BUILDING SECTIONS", [line("x")], entities=[
        storey("9'-7\"", "THIRD FLOOR", "FOURTH FLOOR"),
        storey("8'-6\"", "THIRD FLOOR", "FOURTH FLOOR", "clear_height", "OFFICE")])
    world.page("A-301", "BUILDING SECTIONS", [line("x")], entities=[
        storey("9'-7\"", "THIRD FLOOR", "FOURTH FLOOR"),
        {"kind": "ceiling_height", "value": "9'-0\"", "box": [0, 900, 1, 901],
         "metadata": {"line": "GWB CEILING @ 9'-0\" A.F.F. THIRD FLOOR"}}])
    world.page("A-302", "BUILDING SECTIONS", [line("x")], entities=[storey("10'-0\"", "FIRST FLOOR", "SECOND FLOOR")])
    options = retrieval.floor_height_options(world.db, world.context, "project", QUESTION_3)
    got = {(o["group"], o["value"]) for o in options}
    assert got == {("floor_to_floor", "9'-7\""), ("deck", "8'-6\""), ("ceiling_note", "9'-0\"")}
    (floor,) = [o for o in options if o["group"] == "floor_to_floor"]
    assert {s["sheet"] for s in floor["sources"]} == {"A-300", "A-301"}   # the same value on two sheets is listed once

    answer = block(world, QUESTION_3, [])
    assert len(answer["height_options"]) == 3
    assert all(o["source"] == "drawing" and o["height_ft"] for o in answer["height_options"])
    assert answer["measure_action"] is None and answer["split_text"] is None


def test_a_question_without_a_floor_lists_no_floor_heights(world):
    world.page("A-300", "BUILDING SECTIONS", [line("x")], entities=[storey("9'-7\"", "THIRD FLOOR", "FOURTH FLOOR")])
    assert block(world, "what is the height of wall A3", [])["height_options"] == []


# ---------- a wall type's own height, with its source ----------

def test_a_wall_types_legend_height_and_saved_section_height_are_shown_with_their_source(world):
    legend(world, ("B2", "PARTITION 4'-0\" HIGH, GWB ON EACH SIDE"))
    wall_section(world, extra=[line("9'-0\" CLG. HT.", 1600, 850)])
    sh.save_result(world.db, world.plan, "A3", world.find("A3", ask=never),
                   sh.context_stamp(world.context, world.db, "project"), None)
    answer = block(world, "what is the height of B2 and A3", ["B2", "A3"])
    (b2,) = [o for o in answer["height_options"] if o["tag"] == "B2"]
    assert (b2["source"], b2["height_ft"], b2["method"], b2["sheet"]) == ("legend", 4.0, "printed", "A-101")
    (a3,) = [o for o in answer["height_options"] if o["tag"] == "A3"]
    assert (a3["source"], a3["height_ft"], a3["sheet"], a3["page"]) == ("section", 9.0, "A-300", 2)
    assert answer["measure_action"] is None


# ---------- no height: the measure action, never a number ----------

def test_a_wall_type_with_no_height_gets_the_measure_action_for_an_editor_and_no_number(world):
    legend(world, ("C4", "CONCRETE WALL"))
    answer = block(world, "what is the height of wall C4", ["C4"], editor=True, sheet_id=world.plan.id)
    assert answer["measure_action"] == {"tag": "C4", "sheet_id": world.plan.id, "item_ids": [], "runs": [],
                                        "reason": "No height is printed for this wall type."}
    assert not [o for o in answer["height_options"] if o["source"] in ("legend", "section")]


def test_a_viewer_is_not_offered_the_measure_action(world):
    legend(world, ("C4", "CONCRETE WALL"))
    assert block(world, "what is the height of wall C4", ["C4"], editor=False)["measure_action"] is None


def test_the_measure_action_names_the_traced_runs_its_height_would_be_saved_to(world):
    legend(world, ("C4", "CONCRETE WALL"))
    traced(world, "C4", [])
    answer = block(world, "what is the height of wall C4", ["C4"], editor=True)
    assert answer["measure_action"]["item_ids"] == ["i-C40"]


# ---------- a saved split height is in the answer ----------

def test_a_saved_split_height_is_listed_and_named_in_words(world):
    traced(world, "A3", [share(0.5, 10.0), share(0.5, 8.0)])
    answer = block(world, "what height is wall A3", ["A3"])
    assert answer["split_text"] == "Traced walls (A3): 10 ft and 8 ft, half each."
    assert sorted(o["height_ft"] for o in answer["height_options"] if o["source"] == "traced") == [8.0, 10.0]


def test_a_split_that_is_not_half_each_gives_the_shares(world):
    traced(world, "A3", [share(0.7, 10.0), share(0.3, 8.0)])
    assert block(world, "height of A3", ["A3"])["split_text"] == "Traced walls (A3): 10 ft and 8 ft, 70% at 10 ft, 30% at 8 ft."


def test_the_chatbot_answer_keeps_the_split_even_when_the_model_gives_no_heights(world, monkeypatch):
    traced(world, "A3", [share(0.5, 10.0), share(0.5, 8.0)])
    monkeypatch.setattr(qto_assistant, "analyze", lambda *a, **k: {
        "intent": "wall_question", "corrected_question": "What height is wall A3?", "terms": [], "tags": ["A3"]})
    monkeypatch.setattr(retrieval, "project_context_status", lambda *a, **k: {"available": True})
    monkeypatch.setattr(retrieval, "known_tags", lambda db, project_id: ["A3"])
    monkeypatch.setattr(retrieval, "gather_evidence", lambda *a, **k: [])
    monkeypatch.setattr(qto_assistant, "_budget_used", lambda db, user: False)
    user = SimpleNamespace(id="u", org_id="org", role="owner")
    result = qto_assistant.answer(world.db, world.context, "project", user, "What height is wall A3?", None, [])
    assert "Traced walls (A3): 10 ft and 8 ft, half each." in result["answer"]
    assert {o["height_ft"] for o in result["height_options"] if o["source"] == "traced"} == {8.0, 10.0}
    # The traced split is the estimator's choice, not a printed or sectioned height: an editor may still measure it.
    assert result["measure_action"]["tag"] == "A3" and result["measure_action"]["item_ids"] == ["i-A32"]


# ---------- a measurement on request ----------

def test_asking_to_measure_offers_the_button_without_a_model_call_and_saves_nothing(world, monkeypatch):
    traced(world, "A3", [share(0.5, 10.0), share(0.5, 8.0)])
    monkeypatch.setattr(qto_assistant, "analyze", never)
    monkeypatch.setattr(sh, "default_ask", never)
    monkeypatch.setattr(retrieval, "project_context_status", lambda *a, **k: {"available": True})
    monkeypatch.setattr(retrieval, "known_tags", lambda db, project_id: ["A3"])
    user = SimpleNamespace(id="u", org_id="org", role="owner")
    history = [{"role": "user", "content": "what height is wall A3"}]
    result = qto_assistant.answer(world.db, world.context, "project", user, "measure it", None, history)
    action = result["measure_action"]
    assert action["tag"] == "A3" and action["reason"] == "You asked for a measurement."
    assert action["runs"][0]["split"] and action["runs"][0]["height"].startswith("50% at 10'")
    assert "system's own measurement" in result["answer"]
    assert world.db.get(TakeoffItem, "i-A32").evidence["parts"][0]["height_ft"] == 10.0


def test_a_requested_measurement_runs_once_even_beside_a_printed_height(world):
    wall_section(world, extra=[line("9'-0\" CLG. HT.", 1600, 850)])
    answer = {"shows_wall": True, "top": "deck", "floor_y": 600, "top_y": 178.125, "scale": "", "confidence": 0.7,
              "reason": "wall meets the steel"}
    calls = []
    result = world.find(ask=stub(answer, calls), load_image=blank_image, force_measure=True)
    assert len(calls) == 1 and result["measure_tried"]
    assert any(source["method"] == "measured" for variant in result["variants"] for source in variant["sources"])
