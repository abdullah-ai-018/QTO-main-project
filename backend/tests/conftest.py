import pytest

from app.core.config import settings


@pytest.fixture(autouse=True)
def _protections_off_unless_a_test_turns_them_on(monkeypatch):
    """Request limits, the soft AI cap and the free-disk check are shared state (Redis, the disk of the machine running
    the tests); the tests that are about them switch them on themselves."""
    for name in ("rate_chat_per_min", "rate_ai_start_per_min", "chat_max_concurrent", "min_free_disk_mb"):
        monkeypatch.setattr(settings, name, 0)
    monkeypatch.setattr(settings, "ai_soft_daily_budget_usd", 0.0)
