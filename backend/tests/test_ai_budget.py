from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import Base
from app.models import AiRun, Organization, Project
from app.services.ai import budget, llm, wall_workflow


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(settings, "ai_daily_budget_usd", 1.0)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        session.add(Organization(id="o", name="Company"))
        session.add_all([Project(id=p, org_id="o", name=p) for p in ("p", "p2")])
        session.commit()
        yield session
    engine.dispose()


def test_capped_requests_for_one_company_cannot_race_but_other_companies_can(db):
    def simultaneous():
        with pytest.raises(llm.AIError, match="Another AI request"):
            with budget.company_lock(db, "o"):
                pytest.fail("Concurrent spend must not start")
        with budget.company_lock(db, "another-company"):
            return True
    with budget.company_lock(db, "o"):
        with budget.company_lock(db, "o"):  # nested accounting on the same request does not deadlock
            with ThreadPoolExecutor(1) as pool:
                assert pool.submit(simultaneous).result()
    with budget.company_lock(db, "o"):
        pass  # lock is released even if a provider failed


def test_budget_is_rechecked_and_booked_between_pages_across_projects(db):
    db.add(AiRun(project_id="p2", kind="assistant", status="done", cost_usd=0.99))
    run = AiRun(project_id="p", kind="wall_workflow", status="running", input_tokens=0, output_tokens=0)
    db.add(run)
    db.commit()
    calls = []
    def provider(page):
        calls.append(page)
        return {"page": page}, {"model": "jev-latest", "input_tokens": 1_000_000, "output_tokens": 0}
    result = wall_workflow._call_many(db, run, "jev", provider, [(1,), (2,), (3,)])
    assert calls == [1] and result[0][0] == {"page": 1}
    assert all(isinstance(error, llm.AIError) for error in result[1:])
    assert db.get(AiRun, run.id).cost_usd == pytest.approx(0.042)
    assert budget.exhausted(db, "o")


def test_unknown_prices_cannot_bypass_a_positive_budget(db, monkeypatch):
    with pytest.raises(llm.AIError, match="no verified price"):
        budget.require_priced("gemini", "unknown-model")
    db.add(AiRun(project_id="p", kind="assistant", status="done", cost_usd=None, input_tokens=10))
    db.commit()
    with pytest.raises(llm.AIError, match="unpriced call"):
        budget.exhausted(db, "o")
    monkeypatch.setattr(settings, "ai_daily_budget_usd", 0)
    budget.require_priced("gemini", "unknown-model")
    assert not budget.exhausted(db, "o")


def test_unknown_workflow_cost_remains_unknown_instead_of_zero():
    run = SimpleNamespace(result={}, input_tokens=0, output_tokens=0, cost_usd=0, model=None)
    wall_workflow._account(run, "gemini", {"model": "unknown-model", "input_tokens": 12})
    assert run.cost_usd is None and run.result["usage"]["gemini"]["unpriced_calls"] == 1


def test_a_broken_page_still_does_not_stop_other_pages_with_a_budget(db):
    run = AiRun(project_id="p", kind="wall_workflow", status="running", input_tokens=0, output_tokens=0)
    db.add(run)
    db.commit()
    def provider(page):
        if page == "broken":
            raise OSError("Unreadable image")
        return {"page": page}, {"model": "jev-latest", "input_tokens": 1, "output_tokens": 0}
    result = wall_workflow._call_many(db, run, "jev", provider, [("first",), ("broken",), ("last",)])
    assert result[0][0]["page"] == "first" and result[2][0]["page"] == "last"
    assert isinstance(result[1], llm.AIError) and "could not be read" in str(result[1])
