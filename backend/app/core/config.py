from pydantic_settings import BaseSettings
import math
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

ENVS = {"dev", "staging", "production"}


class Settings(BaseSettings):
    env: str = "dev"  # dev | staging | production
    database_url: str = "postgresql+psycopg://drywall:drywall@db:5432/drywall"
    context_database_url: str = ""
    redis_url: str = "redis://redis:6379/0"
    # The app has no login: every request acts as this one account. It is created on first use.
    app_user_email: str = "demo@example.com"  # the one account the app runs as (no login)
    cors_origins: str = "http://localhost:3000"
    storage_dir: str = "/data/storage"
    render_dpi: int = 150
    max_render_px: int = 8000
    # Seconds one page's ruled-table search may take. Past it the page keeps its text and records "tables skipped: time limit".
    table_time_budget_s: float = 20.0
    max_upload_mb: int = 300
    max_pdf_pages: int = 600
    # Anthropic verifies saved detections and annotations.
    anthropic_api_key: str = ""
    claude_model: str = "claude-opus-5-5"
    claude_effort: str = "medium"  # low | medium | high | xhigh | max
    ai_image_max_px: int = 1600
    ai_mock: bool = False  # legacy dev switch; the wall pipeline is disabled in mock mode
    # Gemini annotates the walls that Jev identified.
    gemini_api_key: str = ""
    gemini_model: str = "gemini-4-hydrogen"  # served through the Interactions API
    typesafe_api_key: str = ""  # Jev decision model
    jev_model: str = "jev-latest"
    wall_check_tier2: str = "claude-sonnet-5-5"  # verification model override; empty uses claude_model
    ai_parallel: int = 4  # pages sent to the model at the same time during analysis
    wall_check_max_walls: int = 400  # per floor plan
    # DeepSeek answers the QTO Assistant's questions from the saved PDF context only (text, never images).
    deepseek_api_key: str = ""
    kreo_api_key: str = ""  # only for scripts/kreo_probe.py, an evaluation tool; the app does not call Kreo
    deepseek_model: str = "deepseek-flash"
    deepseek_base_url: str = "https://api.deepseek.com"
    assistant_provider: str = "deepseek"  # deepseek | gemini: which model answers the QTO Assistant's questions
    assistant_gemini_model: str = ""  # a small, cheap Gemini model for the assistant; empty uses GEMINI_MODEL
    gemini_page_model: str = ""  # a small, cheap Gemini model that reads what each page is; empty uses the assistant model, then GEMINI_MODEL
    # Meaning search for the chatbot: page text is cut into short chunks and each gets an embedding vector.
    embedding_model: str = "gemini-embedding-2"
    embedding_dims: int = 768
    assistant_max_question_chars: int = 600
    assistant_evidence_chars: int = 24000  # PDF text handed to the model with each question
    assistant_history_turns: int = 6  # earlier chat turns kept for follow-up questions
    assistant_timeout_s: float = 60.0  # all chat/embedding calls share this deadline, below the browser's 90s
    # Spending guard. 0 = no daily limit. Counted per company, per UTC day.
    ai_daily_budget_usd: float = 0.0
    # A second, softer daily cap on AI spend that never slows or serialises AI work: a new chat answer, analysis job or
    # embedding run is refused once today's estimated cost (calls with no listed price counted at the dearest listed
    # rate) reaches it. Work already running finishes. 0 = off. Real use so far is under USD 1 a day.
    ai_soft_daily_budget_usd: float = 20.0
    # Request limits per client address, counted in Redis so every API process shares them (0 = off). A request over the
    # limit gets HTTP 429. Chat answers also share a cap on how many run at once, so a stuck client cannot hold every thread.
    rate_chat_per_min: int = 30
    rate_ai_start_per_min: int = 30
    chat_max_concurrent: int = 8
    # OCR for scanned sheets (PaddleOCR, runs in the worker when a scanned PDF is uploaded)
    ocr_enabled: bool = True
    ocr_threads: int = 4
    # Automatic OCR for pages with no usable text (outlined text, pictures). PaddleOCR is slow on a CPU, so it reads a
    # downscaled copy of the sheet, one page at a time, and gives up on a page after a time limit.
    # 0 = no limit: every page that needs OCR is read. A number above 0 caps each PDF; the pages past it are marked skipped.
    ocr_max_pages_per_pdf: int = 0
    ocr_max_side_px: int = 2800  # the sheet image is shrunk to this long side before OCR (150 dpi is 5400 px on 36 in)
    ocr_page_timeout_s: int = 600  # OCR stops starting new tiles on a page after this many seconds
    # PaddleOCR's own share of a page. A page it cannot finish in this time (a dense notes sheet, maps, photos) is handed
    # to OCRia-nano-1 at once, which reads such a page in seconds. After the first tile Paddle also stops early when its
    # pace shows it would not finish in time, so a stuck page costs about this long, not the whole page limit.
    ocr_paddle_budget_s: int = 180
    ocr_retry_timeout_s: int = 900  # a page the estimator asks to read again (a worker task) gets this long instead
    # Seconds OCRia-nano-1, the second engine, gets for a page PaddleOCR could not read, on top of the page's own limit.
    ocr_ocria_timeout_s: int = 300
    # Time limits of one OCR task (retry_page_ocr, read_title_corner). At the soft limit the page is saved as timed out
    # and the queue moves on; the hard limit (the worker kills the task) is above the soft one. One task may run both
    # engines, so ocr_task_limits() raises values too low for the page or retry timeout plus ocr_ocria_timeout_s.
    ocr_task_soft_limit_s: int = 1440
    ocr_task_hard_limit_s: int = 1560
    # Time limits of the document context tasks (index_document_context, embed_document_context). At the soft limit the
    # indexing saves the pages it finished, marks the rest pending and returns; the hard limit (the worker kills the task)
    # must stay above the soft one. A task still marked running after the hard limit plus a grace is reported as failed.
    context_task_soft_limit_s: int = 600
    context_task_hard_limit_s: int = 720
    # Which OCR engine reads sheets. paddle_then_ocria (default) = PaddleOCR, and OCRia-nano-1 through the LiteParse
    # package (requirements-ocria.txt) for a page PaddleOCR cannot read (error, time limit, out of memory, no words).
    # paddle = PaddleOCR only. ocria = OCRia first, PaddleOCR when it fails or finds nothing. auto = as ocria, quietly
    # using PaddleOCR when OCRia is not set up. WARNING: the OCRia-nano-1 weights are under the OCRia-nano-1 Model
    # License (modified Open RAIL-M): free only for organisations under $2M revenue AND under $2M funding, and never for
    # a product that competes with LlamaParse or LlamaCloud. The owner approved it for this project; anyone else running
    # this must read it first.
    ocr_engine: str = "paddle_then_ocria"  # paddle_then_ocria | paddle | ocria | auto
    # Time limits of the render task (process_file, reading an uploaded PDF) and the AI job task (run_ai_job, wall
    # analysis). Soft: the task stops with SoftTimeLimitExceeded and is logged. Hard: the worker kills it. Hard above soft.
    render_task_soft_limit_s: int = 5400
    render_task_hard_limit_s: int = 6000
    ai_job_task_soft_limit_s: int = 5400
    ai_job_task_hard_limit_s: int = 6000
    # Postgres session limits, applied to every connection of both databases (main and context). Milliseconds on the
    # server. An idle transaction is ended after db_idle_in_transaction_timeout_s, so a session left open cannot block an
    # ALTER TABLE at startup. A statement or lock wait longer than these fails instead of hanging.
    db_idle_in_transaction_timeout_s: int = 900
    db_statement_timeout_s: int = 120
    db_lock_timeout_s: int = 5
    # The context database keeps its own, shorter statement limit (row deletes there must stay quick, see indexing.py).
    context_db_statement_timeout_s: int = 15
    # The startup migration (core/migrate.py) runs longer statements, and retries a step that fails on a lock or a lost
    # connection: migrate_max_retries attempts, migrate_retry_delay_s apart, then it stops with a clear message.
    migrate_statement_timeout_s: int = 600
    migrate_max_retries: int = 120
    migrate_retry_delay_s: float = 3.0
    # Which trades are switched on (comma separated: drywall, flooring, roofing). A trade left out is not mounted at all:
    # no routes, no downloads, not offered in the UI. Drywall must stay on.
    enabled_trades: str = "drywall,flooring,roofing"
    # Disk. Uploads are refused (HTTP 507) when the storage disk has less than this much free space (0 = off).
    min_free_disk_mb: int = 2048
    # A PDF that was replaced or deleted keeps its page images for this many days, then they are removed (0 = keep forever).
    archive_retention_days: int = 90
    # The clean-view pictures are made again on demand, so ones not used for this long are removed (0 = keep forever).
    clean_cache_days: int = 30
    # A PDF still "uploaded" this long has lost its task (the queue was emptied): it is queued again. One still
    # "processing" this long after upload, with no worker holding it, is marked failed. Seconds.
    stuck_uploaded_after_s: int = 1800
    stuck_processing_after_s: int = 14400


OCR_LIMIT_MARGIN_S = 120  # model loading, the tile in progress when a limit passes, and saving the result


def ocr_task_limits(s: Settings) -> tuple[int, int]:
    """(soft, hard) seconds of one OCR task: the configured values, never less than what both engines may need."""
    reading = max(s.ocr_page_timeout_s, s.ocr_retry_timeout_s) + s.ocr_ocria_timeout_s
    soft = max(s.ocr_task_soft_limit_s, reading + OCR_LIMIT_MARGIN_S)
    return soft, max(s.ocr_task_hard_limit_s, soft + OCR_LIMIT_MARGIN_S)


def ai_mode(s: Settings) -> str:
    """'mock' when AI_MOCK is on (canned answers, the wall pipeline is off), otherwise 'live'."""
    return "mock" if s.ai_mock else "live"


def startup_problems(s: Settings) -> list[str]:
    """Settings that make production answers fake or the app unsafe in production. Checked here rather than in a
    pydantic validator because pydantic's error prints every input value, API keys included."""
    problems = []
    if s.env not in ENVS:
        problems.append(f"ENV must be one of {sorted(ENVS)}, not {s.env!r}")
    if not math.isfinite(s.assistant_timeout_s) or not 0 < s.assistant_timeout_s <= 75:
        problems.append("ASSISTANT_TIMEOUT_S must be positive and at most 75 seconds (the browser waits 90 seconds)")
    if not math.isfinite(s.ai_daily_budget_usd) or s.ai_daily_budget_usd < 0:
        problems.append("AI_DAILY_BUDGET_USD must be finite and non-negative (0 means unlimited)")
    known = {"drywall", "flooring", "roofing"}
    chosen = {t.strip() for t in s.enabled_trades.split(",") if t.strip()}
    if not chosen <= known or "drywall" not in chosen:
        problems.append("ENABLED_TRADES must list only drywall, flooring and roofing, and must include drywall")
    if not math.isfinite(s.ai_soft_daily_budget_usd) or s.ai_soft_daily_budget_usd < 0:
        problems.append("AI_SOFT_DAILY_BUDGET_USD must be finite and non-negative (0 means off)")
    if s.env == "production":
        for name, value, default in (
            ("DATABASE_URL", s.database_url, "drywall"),
            ("CONTEXT_DATABASE_URL", s.context_database_url, "drywall_context"),
        ):
            if name == "CONTEXT_DATABASE_URL" and not value:
                continue
            try:
                url = make_url(value)
            except (ArgumentError, ValueError):
                problems.append(f"{name} is not a valid database URL")
                continue
            if url.password == default:
                problems.append(f"{name} still uses its default password; set a real one")
        if s.ai_mock:
            problems.append("AI_MOCK=true gives canned AI answers; it is not allowed with ENV=production")
    return problems


settings = Settings()
if _problems := startup_problems(settings):
    raise RuntimeError("Cannot start: " + "; ".join(_problems))
