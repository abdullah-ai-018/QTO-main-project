"""One AI mode for the whole backend: live or mock, read from AI_MOCK in config.py, refused in production when mock."""
from app.core.config import Settings, ai_mode, startup_problems

GOOD_SECRET = "k" * 40
PROD_DB = "postgresql+psycopg://drywall:s3cret-long@db:5432/drywall"


def make(**kw):
    base = dict(_env_file=None, jwt_secret=GOOD_SECRET, env="dev", ai_mock=False,
                database_url="postgresql+psycopg://drywall:drywall@db:5432/drywall")
    return Settings(**{**base, **kw})


def test_mode_is_live_or_mock():
    assert ai_mode(make(ai_mock=False)) == "live"
    assert ai_mode(make(ai_mock=True)) == "mock"


def test_ai_mock_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("AI_MOCK", "true")
    assert ai_mode(Settings(_env_file=None, jwt_secret=GOOD_SECRET)) == "mock"


def test_production_with_mock_is_refused_and_live_production_is_not():
    refused = " ".join(startup_problems(make(env="production", database_url=PROD_DB, ai_mock=True)))
    assert "AI_MOCK=true" in refused
    assert startup_problems(make(env="production", database_url=PROD_DB, ai_mock=False)) == []


def test_mock_is_allowed_outside_production():
    assert startup_problems(make(env="staging", database_url=PROD_DB, ai_mock=True)) == []
