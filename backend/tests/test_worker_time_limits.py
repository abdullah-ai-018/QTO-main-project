"""Every task of the worker has a soft and a hard time limit, and the hard limit is above the soft one."""
from app import worker
from app.core.config import settings


def project_tasks():
    return {name: task for name, task in worker.celery_app.tasks.items() if not name.startswith("celery.")}


def test_every_task_has_both_time_limits():
    tasks = project_tasks()
    assert tasks, "no tasks registered"
    for name, task in tasks.items():
        assert task.soft_time_limit, f"{name} has no soft time limit"
        assert task.time_limit, f"{name} has no hard time limit"
        assert task.time_limit > task.soft_time_limit, f"{name}: hard limit must be above the soft one"


def test_render_and_ai_job_use_the_configured_limits():
    process = project_tasks()["process_file"]
    assert (process.soft_time_limit, process.time_limit) == (
        settings.render_task_soft_limit_s, settings.render_task_hard_limit_s)
    ai_job = project_tasks()["run_ai_job"]
    assert (ai_job.soft_time_limit, ai_job.time_limit) == (
        settings.ai_job_task_soft_limit_s, settings.ai_job_task_hard_limit_s)


def test_configured_limit_pairs_are_ordered():
    for soft, hard in [
        (settings.render_task_soft_limit_s, settings.render_task_hard_limit_s),
        (settings.ai_job_task_soft_limit_s, settings.ai_job_task_hard_limit_s),
        (settings.context_task_soft_limit_s, settings.context_task_hard_limit_s),
        (settings.ocr_task_soft_limit_s, settings.ocr_task_hard_limit_s),
    ]:
        assert hard > soft
