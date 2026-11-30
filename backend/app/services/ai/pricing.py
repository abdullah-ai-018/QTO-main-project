"""What an AI call cost, from each provider's public price list. USD per million tokens.

Every number below was read from the provider's own price page on 2026-11-17 (URL next to it).
A model that is not listed gives None: an unknown cost is reported as unknown, never guessed.
Prices change; re-check the pages when a model or provider is added.
"""

from datetime import datetime, timezone

# Our provider names (as in WALL_CHECK_TIER1) -> price-list provider.
PROVIDER = {"claude": "anthropic", "anthropic": "anthropic", "gemini": "google", "google": "google",
            "deepseek": "deepseek", "jev": "typesafe", "typesafe": "typesafe"}

# (provider, model) -> (input USD / MTok, output USD / MTok)
PRICES: dict[tuple[str, str], tuple[float, float]] = {
    # https://platform.claude.com/docs/en/about-claude/pricing (retrieved 2026-11-17), base input / output
    ("anthropic", "claude-opus-5-5"): (4.00, 20.00),
    ("anthropic", "claude-sonnet-5-5"): (2.00, 10.00),
    ("anthropic", "claude-haiku-5-5"): (0.10, 0.50),  # prompts up to 100,000 tokens; see LONG_PROMPT
    # https://aistudio.google.com/docs/pricing (retrieved 2026-11-17), Standard paid tier, no length tiers
    ("google", "gemini-4-hydrogen"): (1.50, 7.50),
    # same page (retrieved 2026-11-25): Gemini 3.6 Flash, the chatbot's model; output includes thinking tokens.
    # $0.75 / $3.75 through 2026-12-31, then $1.50 / $7.50 (see LATER).
    ("google", "gemini-3.6-flash"): (0.75, 3.75),
    # same page (retrieved 2026-11-30): embeddings for the chatbot's meaning search, text input only
    ("google", "gemini-embedding-2"): (0.20, 0.0),
    ("google", "gemini-embedding-001"): (0.15, 0.0),
    # https://docs.typesafe.ai/models (retrieved 2026-11-17): $42 per billion input tokens, output free
    ("typesafe", "jev-latest"): (0.042, 0.0),
    ("typesafe", "jev-1.14.0"): (0.042, 0.0),
    ("typesafe", "jev-1.13.0"): (0.042, 0.0),
}

# Announced price changes: from that UTC date on, the model costs these prices instead.
LATER: dict[tuple[str, str], tuple[datetime, tuple[float, float]]] = {
    ("google", "gemini-3.6-flash"): (datetime(2027, 1, 1, tzinfo=timezone.utc), (1.50, 7.50)),
}

# https://platform.claude.com/docs/en/about-claude/pricing#long-context-pricing (retrieved 2026-11-17):
# a Claude Haiku 5.5 request whose prompt is over 100,000 tokens pays these prices instead.
LONG_PROMPT: dict[tuple[str, str], tuple[int, tuple[float, float]]] = {
    ("anthropic", "claude-haiku-5-5"): (100_000, (0.50, 2.50)),
}

# https://api-docs.deepseek.com/quick_start/pricing (retrieved 2026-11-17), input at the cache-miss rate.
# Peak 01:00-04:00 and 06:00-10:00 UTC, Monday to Friday; off-peak is half.
# shortcut: Chinese public holidays (off-peak all day) are priced as normal days, and cache hits (cheaper)
# are priced as misses, so DeepSeek costs can read slightly high, never low. Add a holiday list if it matters.
DEEPSEEK = {
    "deepseek-flash": {"peak": (0.30, 1.20), "off_peak": (0.15, 0.60)},
    "deepseek-v4-pro": {"peak": (1.32, 3.96), "off_peak": (0.66, 1.98)},
}
DEEPSEEK_PEAK_HOURS = {1, 2, 3, 6, 7, 8, 9}


def _deepseek_rates(model: str, at: datetime) -> tuple[float, float] | None:
    table = next((v for k, v in DEEPSEEK.items() if model.startswith(k)), None)
    if not table:
        return None
    at = at.astimezone(timezone.utc)
    peak = at.weekday() < 5 and at.hour in DEEPSEEK_PEAK_HOURS
    return table["peak" if peak else "off_peak"]


def _lookup(provider: str, model: str) -> tuple[str, str] | None:
    """Exact model id, or the listed id it starts with (APIs may add a date or version suffix)."""
    if (provider, model) in PRICES:
        return provider, model
    hits = [m for p, m in PRICES if p == provider and model.startswith(m)]
    return (provider, max(hits, key=len)) if hits else None


def estimate_cost(provider: str, model: str | None, in_tok: int, out_tok: int,
                  at: datetime | None = None) -> float | None:
    """USD for one call, or None when this model's price is not in the list."""
    if not model:
        return None
    if model == "mock" or model.startswith("mock-"):
        return 0.0  # canned answers, no API call
    prov = PROVIDER.get(provider, provider)
    if prov == "deepseek":
        rates = _deepseek_rates(model, at or datetime.now(timezone.utc))
    else:
        key = _lookup(prov, model)
        if not key:
            return None
        rates = PRICES[key]
        if key in LATER and (at or datetime.now(timezone.utc)) >= LATER[key][0]:
            rates = LATER[key][1]
        if key in LONG_PROMPT and in_tok > LONG_PROMPT[key][0]:
            rates = LONG_PROMPT[key][1]
    if rates is None:
        return None
    # Not rounded: a small Jev call costs about $0.00001, and rounding each call would skew the sums.
    return (in_tok * rates[0] + out_tok * rates[1]) / 1_000_000
