"""Thin wrapper around the Anthropic Messages API for structured (JSON) extraction from images."""

import base64
import io
import json
import os

import anthropic
from PIL import Image

from app.core.config import settings

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AIError(Exception):
    """A user-facing AI failure (bad key, rate limit, refusal...)."""


class AnswerCutOff(AIError):
    """The model hit its output limit before finishing. Asking about fewer items at once fixes it."""


def api_key() -> str:
    """The Anthropic key the client is built with: the environment first, then settings."""
    return os.environ.get("ANTHROPIC_API_KEY") or settings.anthropic_api_key


def ai_enabled() -> bool:
    return settings.ai_mock or bool(api_key())


_client: anthropic.Anthropic | None = None


def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        # Same key ai_enabled() checks, so "AI is on" never ends in an authentication error.
        _client = anthropic.Anthropic(api_key=api_key(), max_retries=3, timeout=300)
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
    if settings.ai_mock:
        from app.services.ai.llm_mock import mock_extract

        return mock_extract(schema)
    if not ai_enabled():
        raise AIError("AI is not set up. Add ANTHROPIC_API_KEY to the .env file and restart.")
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

    if resp.stop_reason == "refusal":
        raise AIError("The model declined to read this region.")
    if resp.stop_reason == "max_tokens":
        raise AnswerCutOff("The answer was too long and got cut off. Try a smaller region.")
    text = next((b.text for b in resp.content if b.type == "text"), None)
    if not text:
        raise AIError("The model returned no answer.")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise AIError("The model returned invalid JSON.")
    usage = {
        "model": resp.model,
        "input_tokens": resp.usage.input_tokens or 0,
        "output_tokens": resp.usage.output_tokens or 0,
    }
    return data, usage
