"""AI call cost from the providers' published prices (Task 5). Unknown models give None, never a guess."""
from datetime import datetime, timezone

import pytest

from app.services.ai.pricing import estimate_cost

M = 1_000_000


@pytest.mark.parametrize("provider,model,usd", [
    ("claude", "claude-opus-5-5", 4 + 20),
    ("anthropic", "claude-sonnet-5-5", 2 + 10),
    ("claude", "claude-haiku-5-5", 0.50 + 2.50),  # a 1M-token prompt is over 100K: the long-prompt price
    ("gemini", "gemini-4-hydrogen", 1.50 + 7.50),
    ("jev", "jev-latest", 0.042),  # output tokens are free
])
def test_known_models_one_million_tokens_each_way(provider, model, usd):
    assert estimate_cost(provider, model, M, M) == pytest.approx(usd)


def test_haiku_long_prompts_pay_the_higher_price():
    assert estimate_cost("claude", "claude-haiku-5-5", 100_000, 0) == pytest.approx(100_000 * 0.10 / M)
    assert estimate_cost("claude", "claude-haiku-5-5", 100_001, 1000) == pytest.approx((100_001 * 0.50 + 1000 * 2.50) / M)


def test_dated_model_id_uses_its_base_price():
    assert estimate_cost("claude", "claude-sonnet-5-5-20261101", M, 0) == pytest.approx(2.0)


@pytest.mark.parametrize("at,usd", [
    (datetime(2026, 11, 16, 2, 30, tzinfo=timezone.utc), 0.30 + 1.20),   # Monday 02:30 UTC: peak
    (datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc), 0.15 + 0.60),   # Monday noon: off-peak
    (datetime(2026, 11, 21, 2, 30, tzinfo=timezone.utc), 0.15 + 0.60),   # Saturday: off-peak all day
])
def test_deepseek_price_depends_on_the_hour(at, usd):
    assert estimate_cost("deepseek", "deepseek-flash", M, M, at=at) == pytest.approx(usd)


@pytest.mark.parametrize("provider,model", [
    ("claude", "claude-sonnet-9-9"), ("gemini", "gemini-9-pro"), ("deepseek", "deepseek-coder"),
    ("someone", "some-model"), ("claude", None), ("claude", ""),
])
def test_unknown_model_is_none_not_a_guess(provider, model):
    assert estimate_cost(provider, model, M, M) is None


def test_mock_answers_cost_nothing():
    assert estimate_cost("claude", "mock", 500, 500) == 0.0
    assert estimate_cost("gemini", "mock-gemini", 0, 0) == 0.0
