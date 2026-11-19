from pydantic_settings import BaseSettings

ENVS = {"dev", "staging", "production"}
PLACEHOLDER_SECRETS = {"change-me", "change-me-to-a-long-random-string"}
DEV_DB_PASSWORD = ":drywall@"  # the docker-compose default, fine on a laptop only


class Settings(BaseSettings):
    env: str = "dev"  # dev | staging | production
    database_url: str = "postgresql+psycopg://drywall:drywall@db:5432/drywall"
    redis_url: str = "redis://redis:6379/0"
    jwt_secret: str = ""  # required (see startup_problems): signs every login token
    jwt_expire_minutes: int = 60 * 24 * 7
    cors_origins: str = "http://localhost:3000"
    storage_dir: str = "/data/storage"
    render_dpi: int = 150
    max_render_px: int = 8000
    max_upload_mb: int = 300
    # Phase 2: AI. ANTHROPIC_API_KEY from the environment wins; this is the fallback (see llm.api_key).
    anthropic_api_key: str = ""
    claude_model: str = "claude-opus-5-5"
    claude_effort: str = "medium"  # low | medium | high | xhigh | max
    ai_image_max_px: int = 1600
    ai_mock: bool = False  # dev only: canned answers for the demo project, no API calls
    # Second opinion for the AI wall check. Optional: without a key only Claude checks walls.
    gemini_api_key: str = ""
    gemini_model: str = "gemini-4-hydrogen"  # served through the Interactions API
    # How hard Gemini thinks before answering ("low" | "medium" | "high", empty = model default). On the
    # default the wall audit spent all 16k-32k output tokens thinking and never answered; "low" answers.
    gemini_thinking_level: str = "low"
    deepseek_api_key: str = ""
    deepseek_model: str = "deepseek-flash"
    typesafe_api_key: str = ""  # Jev decision model
    jev_model: str = "jev-latest"
    # Which Claude model does which job (CLAUDE_MODEL stays the default for anything else).
    title_block_model: str = "claude-haiku-5-5"
    extract_model: str = "claude-sonnet-5-5"  # wall type legends, door schedules
    # AI wall check: cheap models first, then Claude only for walls they could not settle.
    wall_check_tier1: str = "jev,deepseek"  # any of: jev, deepseek, gemini, claude
    wall_check_tier2: str = "claude-sonnet-5-5"  # Claude model for escalation; empty = no escalation
    wall_check_max_walls: int = 400  # per check; box a smaller area for bigger sheets
    # Spending guard. 0 = no daily limit. Counted per company, per UTC day, from finished runs' cost_usd.
    ai_daily_budget_usd: float = 0.0
    ai_max_sheets_per_request: int = 50
    # OCR for scanned sheets (PaddleOCR, runs in the worker when a scanned PDF is uploaded)
    ocr_enabled: bool = True
    ocr_threads: int = 4


def startup_problems(s: Settings) -> list[str]:
    """Settings that make logins forgeable or fake AI answers in production. Checked here rather than in a
    pydantic validator because pydantic's error prints every input value, API keys included."""
    problems = []
    if s.env not in ENVS:
        problems.append(f"ENV must be one of {sorted(ENVS)}, not {s.env!r}")
    if s.jwt_secret in PLACEHOLDER_SECRETS or len(s.jwt_secret) < 32:
        problems.append("JWT_SECRET must be set to a random string of at least 32 characters, e.g. the output "
                        "of python -c 'import secrets; print(secrets.token_urlsafe(48))'")
    if s.env == "production":
        if DEV_DB_PASSWORD in s.database_url:
            problems.append("DATABASE_URL still uses the default 'drywall' password; set a real one")
        if s.ai_mock:
            problems.append("AI_MOCK=true gives canned AI answers; it is not allowed with ENV=production")
    return problems


settings = Settings()
if _problems := startup_problems(settings):
    raise RuntimeError("Cannot start: " + "; ".join(_problems))
