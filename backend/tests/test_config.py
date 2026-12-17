"""Settings refuse to start when production would fake AI answers (Task 4),
and the AI switches agree with the key the client is really built with."""
import pytest

from app.core.config import Settings, settings, startup_problems
from app.services.ai import llm, wall_workflow

PROD_DB = "postgresql+psycopg://drywall:s3cret-long@db:5432/drywall"


def problems(**kw):
    base = dict(_env_file=None, env="dev", ai_mock=False, context_database_url="",
                database_url="postgresql+psycopg://drywall:drywall@db:5432/drywall")
    return " ".join(startup_problems(Settings(**{**base, **kw})))


def test_dev_allows_the_compose_database_password():
    assert problems() == ""


def test_production_refuses_default_db_password_and_ai_mock():
    assert "DATABASE_URL" in problems(env="production")
    assert "DATABASE_URL" in problems(env="production", database_url=PROD_DB.replace("s3cret-long", "%64rywall"))
    assert "CONTEXT_DATABASE_URL" in problems(
        env="production", database_url=PROD_DB,
        context_database_url="postgresql+psycopg://drywall_context:drywall_context@context-db:5432/drywall_context",
    )
    assert "AI_MOCK" in problems(env="production", database_url=PROD_DB, ai_mock=True)
    assert problems(env="production", database_url=PROD_DB) == ""


def test_unknown_env_refused():
    assert "ENV must be one of" in problems(env="prod")


@pytest.mark.parametrize("timeout", [0, -1, 76, float("inf"), float("nan")])
def test_assistant_deadline_is_finite_and_shorter_than_the_browser_timeout(timeout):
    assert "ASSISTANT_TIMEOUT_S" in problems(assistant_timeout_s=timeout)


def test_message_never_shows_secret_values():
    msg = problems(env="production", anthropic_api_key="sk-ant-SECRET-VALUE")
    assert "sk-ant" not in msg and "drywall@db" not in msg


@pytest.fixture
def no_keys(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    for k in ("anthropic_api_key", "gemini_api_key", "typesafe_api_key"):
        monkeypatch.setattr(settings, k, "")
    monkeypatch.setattr(settings, "ai_mock", False)
    monkeypatch.setattr(llm, "_client", None)


def test_settings_key_alone_turns_ai_on_and_reaches_the_client(no_keys, monkeypatch):
    """Before: ai_enabled() was True from the settings field, but the client only read the env var."""
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-test-from-settings")
    assert wall_workflow.configured("claude")
    assert llm._get_client().api_key == "sk-test-from-settings"


def test_jev_catalog_and_full_workflow_have_different_key_requirements(no_keys, monkeypatch):
    assert not wall_workflow.configured() and not wall_workflow.configured("jev")
    monkeypatch.setattr(settings, "typesafe_api_key", "jev-test")
    assert wall_workflow.configured("jev") and not wall_workflow.configured()
    monkeypatch.setattr(settings, "gemini_api_key", "gemini-test")
    assert not wall_workflow.configured()
    monkeypatch.setattr(settings, "anthropic_api_key", "anthropic-test")
    assert wall_workflow.configured()
    monkeypatch.setattr(settings, "ai_mock", True)
    assert not wall_workflow.configured() and not wall_workflow.configured("jev")
