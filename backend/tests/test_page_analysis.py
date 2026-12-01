"""Gemini reads what a page is from its saved text: the digest it gets, and how its answer is checked."""

import pytest

from app.core.config import settings
from app.services.ai import llm, page_analysis as pa, vision_providers as vp

SCALE = 'SCALE: 3/16" = 1' + "'" + '-0"'


def at(text, x=100, y=100, w=300, h=20):
    return {"text": text, "box": [x, y, x + w, y + h]}


def plan_page():
    return [at("1 PROPOSED FLOOR PLAN", 100, 1500), at(SCALE, 100, 1525), at("PARTITION TYPES", 100, 2500),
            at("A", 100, 2300, 28, 40), at('8" CMU BLOCK WALL', 150, 2300), at("NOTES", 3000, 100), at("1. SEE A-2.0", 3000, 130)]


def answer(**changes):
    base = {"page_kind": "floor_plan", "has_wall_types": True, "floor": "1ST FLOOR", "confidence": 0.9, "reason": "A plan.",
            "drawings": [{"title": "PROPOSED FLOOR PLAN", "scale": SCALE, "type": "floor_plan"},
                         {"title": "PARTITION TYPES", "scale": "", "type": "detail"}]}
    return {**base, **changes}


def test_the_digest_names_each_title_with_its_scale_and_places_every_line():
    digest = pa.page_digest(plan_page(), "A1.0", "PLAN KEY NOTES", 4, (5400, 3600))
    assert "Sheet number read from the title block: A1.0" in digest
    assert "1 PROPOSED FLOOR PLAN  |  SCALE: 3/16" in digest  # the hint pairs a title with the scale under it
    assert "[2%,42%] 1 PROPOSED FLOOR PLAN" in digest         # and every line says where it sits on the page


def test_a_long_page_is_cut_to_a_bounded_digest_that_keeps_the_keyword_lines():
    lines = [at(f"DIM {i}", 100 + (i % 40) * 50, 100 + (i // 40) * 30, 40, 20) for i in range(3000)] + [at("ROOF PLAN", 50, 50)]
    digest = pa.page_digest(lines, None, None, 1, (5400, 3600))
    assert len(digest) <= pa.MAX_DIGEST_CHARS and "ROOF PLAN" in digest


def test_a_wall_plan_with_a_printed_scale_makes_a_floor_plan_with_its_drawings():
    result = pa.classification_from_answer(answer(), plan_page(), 4)
    assert result["kind"] == "floor_plan" and result["has_wall_types"] is True
    assert result["evidence"]["source"] == "gemini_text" and result["evidence"]["wall_plans"] == ["PROPOSED FLOOR PLAN"]


def test_a_page_is_a_floor_plan_only_through_its_drawings_not_through_the_page_label():
    detail_only = answer(drawings=[{"title": "ROOF HATCH", "scale": "", "type": "detail"}])
    assert pa.classification_from_answer(detail_only, plan_page(), 9)["kind"] == "other"
    roof = answer(page_kind="detail", drawings=[{"title": "ROOF PLAN", "scale": SCALE, "type": "roof_plan"}])
    assert pa.classification_from_answer(roof, plan_page(), 7)["kind"] == "detail"  # a roof plan is not a wall plan
    named_plan = answer(page_kind="detail")  # the model says detail, but names a floor plan drawing
    assert pa.classification_from_answer(named_plan, plan_page(), 4)["kind"] == "floor_plan"


def test_no_printed_scale_means_not_a_floor_plan():
    no_scale = [line for line in plan_page() if "SCALE" not in line["text"]]
    result = pa.classification_from_answer(answer(), no_scale, 4)
    assert result["kind"] == "other" and "scale" in result["reason"]
    assert pa.classification_from_answer(answer(), no_scale, 4)["evidence"]["printed_scale"] is False


def test_a_detail_scale_larger_than_one_inch_is_not_a_plan_scale():
    big = [at("1 DETAIL", 100, 100), at('SCALE: 3" = 1' + "'" + '-0"', 100, 125)] + plan_page()[2:]
    assert pa.has_printed_plan_scale(big) is False


def test_an_unsure_answer_is_unknown_and_a_bad_answer_is_refused():
    assert pa.classification_from_answer(answer(confidence=0.2), plan_page(), 4)["kind"] == "unknown"
    with pytest.raises(llm.AIError):
        pa.classification_from_answer({"page_kind": "bridge", "drawings": []}, plan_page(), 4)
    with pytest.raises(llm.AIError):
        pa.classification_from_answer({"page_kind": "other", "drawings": "none"}, plan_page(), 4)


def test_the_model_is_asked_with_text_only_and_the_small_model(monkeypatch):
    seen = {}

    def ask(system, prompt, schema, images, need="walls", max_output_tokens=None, model=None):
        seen.update(images=images, prompt=prompt, model=model, need=need)
        return answer(), {"model": model, "input_tokens": 2000, "output_tokens": 200, "calls": 1}

    monkeypatch.setattr(vp, "ask_gemini", ask)
    monkeypatch.setattr(settings, "gemini_api_key", "key")
    monkeypatch.setattr(settings, "gemini_page_model", "gemini-small")
    result, usage = pa.classify_page_text(plan_page(), "A1.0", "PLAN KEY NOTES", 4, (5400, 3600))
    assert seen["images"] == [] and seen["model"] == "gemini-small" and seen["need"] is None  # no picture is sent
    assert "PROPOSED FLOOR PLAN" in seen["prompt"] and result["kind"] == "floor_plan" and usage["model"] == "gemini-small"


def test_without_a_gemini_key_the_page_is_left_to_jev(monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")
    with pytest.raises(llm.AIError):
        pa.classify_page_text(plan_page(), None, None, 1, (5400, 3600))


# ---- the workflow reads pages with Gemini first and falls back to Jev ----

class Sheet:
    def __init__(self, sid, page_index):
        self.id, self.page_index, self.number, self.title = sid, page_index, "A1.0", "PLANS"
        self.width, self.height, self.image_path = 5400, 3600, f"/x/{sid}.png"


class FakeProvider:
    def classify_page(self, image, lines, number):
        raise AssertionError("Jev must not be asked about a page Gemini read")


def _chunk(*sheets):
    return [(i, sheet, None) for i, sheet in enumerate(sheets)]


def test_gemini_reads_pages_with_text_and_jev_is_not_asked(monkeypatch):
    from app.services.ai import wall_workflow as ww

    calls = []

    def many(db, run, provider, func, jobs):
        calls.append(provider)
        return [({"kind": "floor_plan", "has_wall_types": False, "confidence": .9}, {"model": "g"}) for _ in jobs]

    monkeypatch.setattr(ww, "_call_many", many)
    monkeypatch.setattr(ww, "configured", lambda name=None: True)
    sheets = [Sheet("a", 0), Sheet("b", 1)]
    answers = ww._classify_chunk(None, None, FakeProvider(), _chunk(*sheets), {"a": plan_page(), "b": plan_page()})
    assert calls == ["gemini", "jev"] and set(answers) == {"a", "b"}  # the Jev call has no pages left to read


def test_a_page_gemini_could_not_read_and_a_scan_go_to_jev(monkeypatch):
    from app.services.ai import wall_workflow as ww

    jev_jobs = []

    def many(db, run, provider, func, jobs):
        if provider == "gemini":
            return [llm.AIError("Gemini timed out.") for _ in jobs]  # the one page with text fails
        jev_jobs.extend(job[2] for job in jobs)
        return [({"kind": "other"}, {"model": "jev"}) for _ in jobs]

    monkeypatch.setattr(ww, "_call_many", many)
    monkeypatch.setattr(ww, "configured", lambda name=None: True)
    sheets = [Sheet("text", 0), Sheet("scan", 1)]
    answers = ww._classify_chunk(None, None, FakeProvider(), _chunk(*sheets), {"text": plan_page(), "scan": []})
    assert sorted(jev_jobs) == [1, 2] and set(answers) == {"text", "scan"}  # both pages are read by Jev (page numbers 1 and 2)


def test_without_a_gemini_key_every_page_goes_to_jev(monkeypatch):
    from app.services.ai import wall_workflow as ww

    seen = []

    def many(db, run, provider, func, jobs):
        seen.append(provider)
        return [({"kind": "other"}, {"model": "jev"}) for _ in jobs]

    monkeypatch.setattr(ww, "_call_many", many)
    monkeypatch.setattr(ww, "configured", lambda name=None: name != "gemini")
    ww._classify_chunk(None, None, FakeProvider(), _chunk(Sheet("a", 0)), {"a": plan_page()})
    assert seen == ["jev"]


# ---- one page with no text must not stop the whole PDF ----

class Db:
    def __init__(self):
        self.commits = 0

    def commit(self):
        self.commits += 1


class Page:
    def __init__(self, has_wall_types):
        self.classification = {"kind": "detail", "has_wall_types": has_wall_types}
        self.wall_types, self.catalog_stage, self.catalog_warning = None, "wall_information", None


class NeverAsked:
    def extract_wall_types(self, *args, **kwargs):
        raise AssertionError("a page with no text has nothing to extract")


def test_a_wall_types_page_with_no_text_is_warned_about_and_the_pdf_goes_on():
    """Real failure (page 63 of a plumbing detail sheet, flagged by Jev, text drawn as lines): "no readable PDF text"
    stopped the whole run, so no page was marked."""
    from app.services.ai import wall_workflow as ww

    db, page = Db(), Page(True)
    ww._read_page_types(db, None, NeverAsked(), None, Sheet("s", 62), page, [])
    assert page.wall_types == [] and page.catalog_stage == "ready" and page.catalog_warning == ww.NO_TEXT_WARNING
    assert db.commits == 1


def test_a_page_with_no_text_that_was_not_flagged_has_no_warning():
    from app.services.ai import wall_workflow as ww

    page = Page(False)
    ww._read_page_types(Db(), None, NeverAsked(), None, Sheet("s", 5), page, [])
    assert page.wall_types == [] and page.catalog_stage == "ready" and page.catalog_warning is None
