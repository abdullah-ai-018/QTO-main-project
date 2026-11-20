"""Settings refuse to start when logins could be forged or production would fake AI answers (Task 4),
and the AI switches agree with the key the client is really built with."""
import pytest

from app.core.config import Settings, settings, startup_problems
from app.services.ai import llm, wall_workflow

GOOD = "k" * 40
PROD_DB = "postgresql+psycopg://drywall:s3cret-long@db:5432/drywall"


def problems(**kw):
    base = dict(_env_file=None, jwt_secret=GOOD, env="dev", ai_mock=False,
                database_url="postgresql+psycopg://drywall:drywall@db:5432/drywall")
    return " ".join(startup_problems(Settings(**{**base, **kw})))


@pytest.mark.parametrize("secret", ["", "change-me", "change-me-to-a-long-random-string", "short", "x" * 31])
def test_missing_weak_or_placeholder_jwt_secret_refused(secret):
    assert "JWT_SECRET" in problems(jwt_secret=secret)


def test_dev_allows_the_compose_database_password():
    assert problems() == ""


def test_production_refuses_default_db_password_and_ai_mock():
    assert "DATABASE_URL" in problems(env="production")
    assert "AI_MOCK" in problems(env="production", database_url=PROD_DB, ai_mock=True)
    assert problems(env="production", database_url=PROD_DB) == ""


def test_unknown_env_refused():
    assert "ENV must be one of" in problems(env="prod")


def test_message_never_shows_secret_values():
    msg = problems(env="production", jwt_secret="tiny", anthropic_api_key="sk-ant-SECRET-VALUE")
    assert "sk-ant" not in msg and "tiny" not in msg and "drywall@db" not in msg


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
