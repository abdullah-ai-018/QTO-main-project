"""The flooring trade's one paid call, on the shared Gemini client, and what a caller needs to keep it inside the daily
limit.

The caller (a job or a router) does:

    with budget.company_lock(db, org_id):
        check_budget(db, org_id)                        # raises AIError before any money is spent
        result = read_schedule(page, ask_ai=ask_ai)
        record_usage(db, project_id, result.usage, ...)  # books it, so it counts toward the limit
"""

from app.core.config import settings
from app.models import AiRun
from app.services.ai import budget, spend_guard
from app.services.ai.llm import AIError
from app.services.ai.pricing import estimate_cost
from app.services.ai.vision_providers import ask_gemini

MAX_OUTPUT_TOKENS = 16000
RUN_KIND = "flooring_schedule"  # AiRun.kind is at most 20 characters


def model_name() -> str:
    """The small model that reads pages, falling back to the assistant's and then the main one."""
    return settings.gemini_page_model or settings.assistant_gemini_model or settings.gemini_model


def ask_ai(system: str, prompt: str, schema: dict, images: list[bytes], need: str | None = "rows") -> tuple[dict, dict]:
    """One Gemini call. Returns (answer, usage); usage has provider, model, calls, input_tokens, output_tokens.
    An AIError raised after the call was made carries the same usage in `.usage`."""
    if not settings.gemini_api_key:
        raise AIError("Set GEMINI_API_KEY to read a scanned finish schedule.")
    try:
        data, usage = ask_gemini(system, prompt, schema, images, need=need,
                                 max_output_tokens=MAX_OUTPUT_TOKENS, model=model_name())
    except AIError as exc:
        if getattr(exc, "usage", None):
            exc.usage["provider"] = "gemini"
        raise
    return data, {**usage, "provider": "gemini"}


def check_budget(db, org_id: str | None) -> None:
    """Raise AIError when today's soft cap or the strict daily budget is already used up."""
    spend_guard.check_job(db, org_id)
    if org_id and budget.exhausted(db, org_id):
        raise AIError("Today's AI budget is used up. It resets at 00:00 UTC.")


def record_usage(db, project_id: str, usage: dict | None, *, file_id: str | None = None,
                 sheet_id: str | None = None, user_id: str | None = None) -> None:
    """Book one call as an ai_runs row (trade "flooring") and commit. Nothing to book when no call was made."""
    if not usage or not usage.get("calls"):
        return
    tokens_in = int(usage.get("input_tokens") or 0)
    tokens_out = int(usage.get("output_tokens") or 0)
    model = str(usage.get("model") or "")[:60]
    cost = estimate_cost("gemini", model, tokens_in, tokens_out)  # None: unpriced, never guessed
    db.add(AiRun(project_id=project_id, file_id=file_id, sheet_id=sheet_id, kind=RUN_KIND, trade="flooring",
                 status="done", model=model, input_tokens=tokens_in, output_tokens=tokens_out,
                 cost_usd=None if cost is None else round(cost, 6), created_by=user_id,
                 result={"calls": usage["calls"], "provider": "gemini"}))
    db.commit()
