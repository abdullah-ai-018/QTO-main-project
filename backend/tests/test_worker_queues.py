"""Slow text reading and OCR run on their own queue, uploads are read on the render queue, and the compose file runs a
worker for every queue."""

from pathlib import Path

import pytest

from app import worker


def test_indexing_tasks_never_share_the_analysis_queue():
    routes = worker.celery_app.conf.task_routes
    for name in ("index_document_context", "embed_document_context", "purge_document_context"):
        assert routes[name] == {"queue": worker.INDEXING_QUEUE}
        assert name in worker.celery_app.tasks
    assert "run_ai_job" not in routes


def test_reading_an_upload_never_waits_behind_wall_analysis():
    routes = worker.celery_app.conf.task_routes
    assert routes["process_file"] == {"queue": worker.RENDER_QUEUE}
    assert worker.RENDER_QUEUE not in ("celery", worker.INDEXING_QUEUE)


def test_compose_serves_every_queue():
    compose = Path(__file__).resolve().parents[2] / "docker-compose.yml"
    if not compose.is_file():  # inside the backend container only the backend folder is mounted
        pytest.skip("docker-compose.yml is not available here")
    commands = [row.split("command:", 1)[1] for row in compose.read_text(encoding="utf-8").splitlines()
                if "command:" in row and " celery " in row]
    queues = [command.split(" -Q ", 1)[1].split()[0] for command in commands]
    assert sorted(queues) == sorted(["celery", worker.INDEXING_QUEUE, worker.RENDER_QUEUE])


def test_the_indexing_worker_runs_one_ocr_task_at_a_time():
    compose = Path(__file__).resolve().parents[2] / "docker-compose.yml"
    if not compose.is_file():
        pytest.skip("docker-compose.yml is not available here")
    indexer = [row for row in compose.read_text(encoding="utf-8").splitlines() if f"-Q {worker.INDEXING_QUEUE}" in row]
    assert len(indexer) == 1 and "--concurrency=1" in indexer[0]
