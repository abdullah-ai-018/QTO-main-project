"""Thin wrapper around the Anthropic Messages API for structured (JSON) extraction from images."""

import base64
import io
import json
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

import anthropic
import httpx
from PIL import Image

from app.core.config import settings

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AIError(Exception):
    """A user-facing AI failure (bad key, rate limit, refusal...)."""


_REQUEST_DEADLINE: ContextVar[float | None] = ContextVar("ai_request_deadline", default=None)


@contextmanager
def request_deadline(seconds: float):
    deadline = monotonic() + seconds
    previous = _REQUEST_DEADLINE.get()
    token = _REQUEST_DEADLINE.set(min(previous, deadline) if previous is not None else deadline)
    try:
        yield
    finally:
        _REQUEST_DEADLINE.reset(token)


def remaining_time() -> float | None:
    deadline = _REQUEST_DEADLINE.get()
    if deadline is None:
        return None
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise AIError("The assistant request timed out.")
    return remaining


def http_post(url: str, **kwargs) -> httpx.Response:
    """Keep legacy transports unchanged; assistant requests have a real wall-clock deadline."""
    remaining = remaining_time()
    if remaining is None:
        return httpx.post(url, **kwargs)

    async def bounded():
        async with asyncio.timeout(remaining):
            async with httpx.AsyncClient() as client:
                return await client.post(url, **kwargs)
    try:
        return asyncio.run(bounded())
    except TimeoutError as exc:
        raise AIError("The assistant request timed out.") from exc


def api_key() -> str:
    """The Anthropic key the client is built with (read once, in config.py)."""
    return settings.anthropic_api_key


_client: anthropic.Anthropic | None = None


def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        # Connections that drop mid-answer are retried by the SDK with backoff; five retries ride out a short network blip.
        _client = anthropic.Anthropic(api_key=api_key(), max_retries=5, timeout=300)
    return _client


def png_block(img: Image.Image, max_px: int | None = None) -> dict:
    """Downscale (never upscale) and encode a PIL image as an image content block."""
    max_px = max_px or settings.ai_image_max_px
    img = img.convert("RGB")
    img.thumbnail((max_px, max_px), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": base64.standard_b64encode(buf.getvalue()).decode()},
    }


def extract_json(system: str, content: list[dict], schema: dict, max_tokens: int = 16000,
                 model: str | None = None) -> tuple[dict, dict]:
    """Ask Claude for JSON matching `schema`. Returns (data, usage). `model` overrides CLAUDE_MODEL."""
    model = model or settings.claude_model
    from app.services.ai.budget import require_priced
    require_priced("claude", model)
    if settings.ai_mock:
        raise AIError("Turn off AI mock mode to run live Claude verification.")
    if not api_key():
        raise AIError("Claude is not configured. Add ANTHROPIC_API_KEY to the .env file and restart.")
    try:
        kwargs = {}
        if "haiku" not in model:
            # If the model declines, the API retries on a fallback model in the same call
            # (not offered for Haiku models).
            kwargs = {"betas": [FALLBACK_BETA], "fallbacks": "default"}
        resp = _get_client().beta.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": content}],
            output_config={
                "effort": settings.claude_effort,
                "format": {"type": "json_schema", "schema": schema},
            },
            **kwargs,
        )
    except anthropic.AuthenticationError:
        raise AIError("The Anthropic API key is not valid.")
    except anthropic.PermissionDeniedError:
        raise AIError("This API key cannot use the configured model.")
    except anthropic.RateLimitError:
        raise AIError("Rate limited by the Anthropic API. Try again in a minute.")
    except anthropic.BadRequestError as e:
        raise AIError(f"The AI request was rejected: {e.message}")
    except anthropic.APIStatusError as e:
        raise AIError(f"Anthropic API error ({e.status_code}). Try again later.")
    except anthropic.APIConnectionError:
        raise AIError("Could not reach the Anthropic API.")

    usage = {
        "model": resp.model,
        "input_tokens": resp.usage.input_tokens or 0,
        "output_tokens": resp.usage.output_tokens or 0,
    }
    try:
        if resp.stop_reason == "refusal":
            raise AIError("Claude declined to verify the supplied walls.")
        if resp.stop_reason == "max_tokens":
            raise AIError("Claude reached its verification response token limit.")
        text = next((b.text for b in resp.content if b.type == "text"), None)
        if not text:
            raise AIError("Claude returned no verification assessment.")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise AIError("Claude returned invalid verification JSON.") from exc
        return data, usage
    except AIError as exc:
        exc.usage = usage
        raise
