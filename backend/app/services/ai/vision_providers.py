"""REST transports for Gemini Interactions and TypeSafe Jev."""

import base64
import json
import logging
import re
import uuid
from time import sleep

import httpx

from app.core.config import settings
from app.services.ai.llm import AIError
from app.services.ai import llm

TIMEOUT = httpx.Timeout(240.0, connect=20.0)
logger = logging.getLogger(__name__)


def _b64(png: bytes) -> str:
    return base64.standard_b64encode(png).decode()


def _json_from_text(text: str, who: str, need: str | None = "walls") -> dict:
    """Models without a strict schema mode sometimes wrap JSON in prose or a code fence.
    need: the list field the answer must have (None: any JSON object)."""
    text = (text or "").strip()
    m = re.search(r"\{.*\}", text, re.S)
    try:
        data = json.loads(m.group(0) if m else text)
    except (json.JSONDecodeError, AttributeError):
        raise AIError(f"{who} returned invalid JSON.")
    if not isinstance(data, dict) or (need is not None and not isinstance(data.get(need), list)):
        raise AIError(f"{who} returned an answer in the wrong shape.")
    return data


def _http_error(who: str, e: httpx.HTTPStatusError) -> AIError:
    code = e.response.status_code
    msg = {401: f"The {who} API key is not valid.", 402: f"The {who} account is out of credit.",
           403: f"This {who} key cannot use the configured model.", 404: f"{who}: model not found.",
           429: f"Rate limited by {who}. Try again in a minute."}.get(code)
    if not msg:
        try:
            detail = e.response.json()
        except ValueError:
            detail = e.response.text
        msg = f"{who} API error ({code}): {str(detail)[:200]}"
    return AIError(msg)


def _post(who: str, url: str, headers: dict, body: dict) -> dict:
    attempts = 1 if llm.remaining_time() is not None else 3
    for attempt in range(attempts):
        try:
            response = llm.http_post(url, headers=headers, json=body, timeout=TIMEOUT)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if attempt + 1 == attempts or status not in {429, 502, 503, 504}:
                raise _http_error(who, exc) from exc
            logger.warning("%s request attempt %s returned HTTP %s", who, attempt + 1, status)
        except httpx.HTTPError as exc:
            # A connection that drops or times out (ReadError, RemoteProtocolError, ...) is as often a passing network
            # fault as a refusal, so it is tried again like a failed connect; the answer for a bad request is not retried.
            if attempt + 1 == attempts or not isinstance(exc, httpx.TransportError):
                raise AIError(f"Could not reach {who}: {type(exc).__name__}.") from exc
            logger.warning("%s request attempt %s failed (%s)", who, attempt + 1, type(exc).__name__)
        else:
            try:
                data = response.json()
            except ValueError as exc:
                raise AIError(f"{who} returned an invalid API response.") from exc
            if not isinstance(data, dict):
                raise AIError(f"{who} returned an invalid API response.")
            return data
        sleep(2 ** attempt)
    raise AIError(f"Could not reach {who}.")


# ------------------------------------------------------------------ Gemini (Interactions API)

class GeminiOutputLimit(AIError):
    def __init__(self, usage: dict):
        super().__init__("Gemini reached its response token limit twice while annotating this wall.")
        self.usage = usage


def ask_gemini(system: str, prompt: str, schema: dict, images: list[bytes], need: str | None = "walls",
               max_output_tokens: int | None = None, model: str | None = None) -> tuple[dict, dict]:
    """max_output_tokens: when given, a single call with only that limit (short answers); need=None accepts any object."""
    parts = [{"type": "image", "data": _b64(b), "mime_type": "image/png"} for b in images]
    parts.append({"type": "text", "text": f"{prompt}\n\nAnswer with only one JSON object matching this schema:\n{json.dumps(schema)}"})
    model = model or settings.gemini_model
    from app.services.ai.budget import require_priced
    require_priced("gemini", model)
    hydrogen = model.startswith("gemini-4-hydrogen")
    # The limit includes reasoning tokens. Hydrogen supports a 64K synchronous response.
    limits = (32768, 65536) if hydrogen else (16000, 32768)
    if max_output_tokens is not None:
        limits = (max_output_tokens,)
    usage = {"model": model, "input_tokens": 0, "output_tokens": 0, "calls": 0}
    for attempt, limit in enumerate(limits):
        config = {"max_output_tokens": limit}
        if max_output_tokens is not None:
            config["thinking_level"] = "minimal"  # short answers: spend the budget on the answer, not on reasoning
        if attempt and hydrogen:
            config["thinking_level"] = "medium"
        body = {"model": model, "system_instruction": system, "input": parts, "generation_config": config,
                "store": False}
        if schema:
            body["response_format"] = {"type": "text", "mime_type": "application/json", "schema": schema}
        data = _post("Gemini", "https://generativelanguage.googleapis.com/v1beta/interactions",
                     {"x-goog-api-key": settings.gemini_api_key, "Api-Revision": "2026-05-20"}, body)
        u = data.get("usage") or {}
        usage["calls"] += 1
        usage["input_tokens"] += u.get("total_input_tokens") or 0
        usage["output_tokens"] += (u.get("total_output_tokens") or 0) + (u.get("total_thought_tokens") or 0)
        usage["model"] = data.get("model") or model
        status = data.get("status")
        if status == "incomplete":
            continue
        text = "".join(c.get("text", "") for st in data.get("steps", []) if st.get("type") == "model_output"
                       for c in st.get("content", []) if c.get("type") == "text")
        try:
            if status != "completed" or not text:
                raise AIError(f"Gemini returned no complete answer (status {status}).")
            return _json_from_text(text, "Gemini", need), usage
        except AIError as exc:
            exc.usage = usage
            raise
    raise GeminiOutputLimit(usage)


def ask_gemini_text(system: str, user: str, *, max_tokens: int = 1500) -> tuple[dict, dict]:
    """The assistant's text-only question to Gemini (a stand-in for DeepSeek while that account has no credit).
    Uses the small model named by ASSISTANT_GEMINI_MODEL (default GEMINI_MODEL) with minimal reasoning."""
    if not settings.gemini_api_key:
        raise AIError("Set GEMINI_API_KEY to use the assistant with Gemini.")
    return ask_gemini(system, user, {}, [], need=None, max_output_tokens=max_tokens,
                      model=settings.assistant_gemini_model or None)


# ------------------------------------------------------------------ DeepSeek (text-only chat completions)

def _json_object_from_text(text: str, who: str) -> dict:
    """Like _json_from_text, but accepts any JSON object (the assistant's answer shape is checked by its caller)."""
    text = (text or "").strip()
    m = re.search(r"\{.*\}", text, re.S)
    try:
        data = json.loads(m.group(0) if m else text)
    except (json.JSONDecodeError, AttributeError):
        raise AIError(f"{who} returned invalid JSON.")
    if not isinstance(data, dict):
        raise AIError(f"{who} returned an answer in the wrong shape.")
    return data


def ask_deepseek(system: str, user: str, *, max_tokens: int = 1500) -> tuple[dict, dict]:
    """One OpenAI-compatible chat completion in JSON mode. DeepSeek reads text only.

    JSON mode requires the word "json" in the prompt, so the caller's `system` text must include it (for example
    "Answer with one JSON object ..."). Returns (parsed JSON object, usage); usage carries model, calls and tokens.
    """
    if not settings.deepseek_api_key:
        raise AIError("Set DEEPSEEK_API_KEY to use the assistant.")
    model = settings.deepseek_model
    from app.services.ai.budget import require_priced
    require_priced("deepseek", model)
    body = {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0, "max_tokens": max_tokens, "response_format": {"type": "json_object"}}
    data = _post("DeepSeek", f"{settings.deepseek_base_url.rstrip('/')}/chat/completions",
                 {"Authorization": f"Bearer {settings.deepseek_api_key}"}, body)
    u = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    usage = {"model": data.get("model") or model, "calls": 1,
             "input_tokens": u.get("prompt_tokens") or 0, "output_tokens": u.get("completion_tokens") or 0}
    choices = data.get("choices")
    message = choices[0].get("message") if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        error = AIError("DeepSeek returned no answer.")
        error.usage = usage
        raise error
    try:
        return _json_object_from_text(message.get("content") or "", "DeepSeek"), usage
    except AIError as exc:
        exc.usage = usage
        raise


# ------------------------------------------------------------------ Jev (TypeSafe decision model)

JEV_BATCH = 4  # Bound the combined image/question context of each request.


def ask_jev(state: str, questions: dict[str, dict], png: bytes | None = None) -> tuple[dict, dict]:
    """Send native System One questions, with an optional image in the shared state."""
    from app.services.ai.budget import require_priced
    require_priced("jev", settings.jev_model)
    headers = {"Authorization": f"Bearer {settings.typesafe_api_key}"}
    body = {"model": settings.jev_model, "state": state, "questions": questions}
    if png is not None:
        key = f"IMG_{uuid.uuid4().hex}"
        headers["TypeSafe-Danger-Zone-Images"] = "true"
        body["state"] = {"context": state, "drawing": key}
        body["assets"] = {key: {"type": "image", "format": "png", "data_base64": _b64(png)}}
    data = _post("Jev", "https://api.typesafe.ai/v1/systemone", headers, body)
    answers = data.get("answers")
    tokens = data.get("usage") or {}
    usage = {"model": data.get("model") or settings.jev_model, "calls": 1,
             "input_tokens": tokens.get("input_tokens") or 0, "output_tokens": tokens.get("output_tokens") or 0}
    if not isinstance(answers, dict) or any(not isinstance(answers.get(key), dict) for key in questions):
        error = AIError("Jev omitted or returned an invalid answer to a required wall question.")
        error.usage = usage
        raise error
    return answers, usage
