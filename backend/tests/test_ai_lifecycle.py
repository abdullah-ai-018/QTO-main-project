from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.db import Base
from app.models import AiRun, Organization, PlanFile, Project, User
from app.routers import ai, rooms_doors
from app.services.ai import ai_tasks


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, autoflush=False, expire_on_commit=False) as session:
        session.add_all([
            Organization(id="org", name="Estimator"),
            User(id="user", email="wall@example.test", name="Estimator", password_hash="unused", org_id="org"),
            Project(id="project", name="Test", org_id="org"),
            PlanFile(id="plan-a", project_id="project", filename="first.pdf", path="first.pdf"),
            PlanFile(id="plan-b", project_id="project", filename="second.pdf", path="second.pdf"),
        ])
        session.commit()
        yield session
    engine.dispose()


def test_legacy_workflows_are_not_routes():
    routes = {route.path for router in (ai.router, rooms_doors.router) for route in router.routes}
    assert routes.isdisjoint({
        "/projects/{project_id}/ai/sheet-info",
        "/ai/runs/{run_id}/apply-sheet-info",
        "/sheets/{sheet_id}/ai/extract",
        "/ai/runs/{run_id}/apply-classifications",
        "/projects/{project_id}/ai/drywall-types",
        "/projects/{project_id}/detect-batch",
        "/projects/{project_id}/detect-status",
        "/sheets/{sheet_id}/detect-doors",
        "/ai/runs/{run_id}/apply-doors",
    })
    assert "/sheets/{sheet_id}/detect-rooms" in routes
    assert "/ai/runs/{run_id}" in routes


def test_catalog_jobs_are_scoped_to_each_pdf(db, monkeypatch):
    dispatched = []
    monkeypatch.setattr(ai.run_ai_job_task, "delay", dispatched.append)
    user = db.get(User, "user")
    first = AiRun(project_id="project", file_id="plan-a", kind="wall_catalog")
    second = AiRun(project_id="project", file_id="plan-b", kind="wall_catalog")
    ai.enqueue(db, [first], user)
    ai.enqueue(db, [second], user)
    assert dispatched == [first.id, second.id]

    with pytest.raises(HTTPException) as conflict:
        ai.enqueue(db, [AiRun(project_id="project", file_id="plan-a", kind="wall_catalog")], user)
    assert conflict.value.status_code == 409
    assert dispatched == [first.id, second.id]


def test_broker_failure_persists_actionable_error(db, monkeypatch):
    def unavailable(_run_id):
        raise ai.BrokerError("private-broker-host")

    monkeypatch.setattr(ai.run_ai_job_task, "delay", unavailable)
    run = AiRun(project_id="project", file_id="plan-a", kind="wall_catalog")
    ai.enqueue(db, [run], db.get(User, "user"))
    assert run.status == "failed"
    assert run.error == "Could not reach the AI worker. Try again."


def test_resume_restarts_the_queue_timeout(db, monkeypatch):
    monkeypatch.setattr(ai.run_ai_job_task, "delay", lambda _: None)
    old = datetime.now(timezone.utc) - timedelta(days=1)
    run = AiRun(project_id="project", file_id="plan-a", kind="wall_catalog",
                status="failed", created_at=old, updated_at=old, error="Timeout")
    db.add(run)
    db.commit()
    ai.enqueue(db, [run], db.get(User, "user"))
    assert ai.clear_stuck(db, "project") == 0
    assert run.status == "queued" and run.error is None


def test_soft_time_limit_queues_the_job_again_until_the_resume_cap(db, monkeypatch):
    from celery.exceptions import SoftTimeLimitExceeded

    from app.services.ai import wall_workflow

    def out_of_time(run, session):
        raise SoftTimeLimitExceeded()

    monkeypatch.setattr(wall_workflow, "execute", out_of_time)
    monkeypatch.setattr(ai_tasks, "SessionLocal", sessionmaker(bind=db.get_bind()))
    run = AiRun(project_id="project", file_id="plan-a", kind="wall_catalog", status="queued")
    db.add(run)
    db.commit()

    assert ai_tasks.run_ai_job(run.id) == ai_tasks.RESUME
    db.refresh(run)
    assert run.status == "queued" and run.result["resumes"] == 1

    run.result = {"resumes": ai_tasks.MAX_RESUMES}
    run.status = "queued"
    db.commit()
    assert ai_tasks.run_ai_job(run.id) is None
    db.refresh(run)
    assert run.status == "failed" and "time limit" in run.error


def test_legacy_title_job_redelivery_never_calls_claude(db, monkeypatch):
    run = AiRun(project_id="project", kind="sheet_info")
    db.add(run)
    db.commit()
    monkeypatch.setattr(ai_tasks, "SessionLocal", sessionmaker(bind=db.get_bind()))

    ai_tasks.run_ai_job(run.id)
    db.refresh(run)
    assert run.status == "failed"
    assert "retired" in run.error
    assert run.input_tokens == run.output_tokens == 0

