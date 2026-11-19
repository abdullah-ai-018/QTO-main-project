"""Non-Claude vision models used by the AI wall check. Each returns (data, usage) where data is
{"walls": [{n, is_wall, is_drywall, type_tag, confidence, reason}]}, the same shape Claude returns.

- DeepSeek: OpenAI-compatible chat completions, image as a data URL, JSON object mode.
- Gemini: the Interactions API (new keys can't use generateContent).
- Jev (TypeSafe): a decision model. Instead of free text it answers typed questions with
  probabilities, so every wall becomes a few yes/no and choice questions.
"""

import base64
import json
import re
import uuid

import httpx

from app.core.config import settings
from app.services.ai.llm import AIError, AnswerCutOff

TIMEOUT = httpx.Timeout(240.0, connect=20.0)


def _b64(png: bytes) -> str:
    return base64.standard_b64encode(png).decode()


def _json_from_text(text: str, who: str, need: str = "walls") -> dict:
    """Models without a strict schema mode sometimes wrap JSON in prose or a code fence.
    need: the list field the answer must have."""
    text = (text or "").strip()
    m = re.search(r"\{.*\}", text, re.S)
    try:
        data = json.loads(m.group(0) if m else text)
    except (json.JSONDecodeError, AttributeError):
        raise AIError(f"{who} returned invalid JSON.")
    if not isinstance(data, dict) or not isinstance(data.get(need), list):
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
    try:
        r = httpx.post(url, headers=headers, json=body, timeout=TIMEOUT)
        r.raise_for_status()
        return r.json()
    except httpx.HTTPStatusError as e:
        raise _http_error(who, e)
    except httpx.HTTPError as e:
        raise AIError(f"Could not reach {who}: {e}"[:300])


# ------------------------------------------------------------------ DeepSeek

def ask_deepseek(system: str, prompt: str, schema: dict, images: list[bytes]) -> tuple[dict, dict]:
    content = [{"type": "image_url", "image_url": {"url": f"data:image/png;base64,{_b64(b)}"}} for b in images]
    content.append({"type": "text", "text": f"{prompt}\n\nAnswer with one JSON object matching this schema:\n{json.dumps(schema)}"})
    data = _post("DeepSeek", "https://api.deepseek.com/chat/completions",
                 {"Authorization": f"Bearer {settings.deepseek_api_key}"},
                 {"model": settings.deepseek_model, "max_tokens": 16000, "response_format": {"type": "json_object"},
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]})
    choice = (data.get("choices") or [{}])[0]
    if choice.get("finish_reason") == "length":
        raise AnswerCutOff("DeepSeek's answer was cut off. Box a smaller area.")
    u = data.get("usage") or {}
    return _json_from_text(choice.get("message", {}).get("content", ""), "DeepSeek"), {
        "model": data.get("model", settings.deepseek_model),
        "input_tokens": u.get("prompt_tokens", 0), "output_tokens": u.get("completion_tokens", 0)}


# ------------------------------------------------------------------ Gemini (Interactions API)

def gemini_generation_config() -> dict:
    """Output limit plus thinking level. Without a level Gemini can spend the whole output budget thinking
    and return no answer (seen on the wall audit: 31,997 of 32,000 tokens spent thinking)."""
    cfg = {"max_output_tokens": 16000}
    if settings.gemini_thinking_level.strip():
        cfg["thinking_level"] = settings.gemini_thinking_level.strip()
    return cfg


def ask_gemini(system: str, prompt: str, schema: dict, images: list[bytes], need: str = "walls") -> tuple[dict, dict]:
    parts = [{"type": "image", "data": _b64(b), "mime_type": "image/png"} for b in images]
    parts.append({"type": "text", "text": f"{prompt}\n\nAnswer with only one JSON object matching this schema:\n{json.dumps(schema)}"})
    data = _post("Gemini", "https://generativelanguage.googleapis.com/v1beta/interactions",
                 {"x-goog-api-key": settings.gemini_api_key},
                 {"model": settings.gemini_model, "system_instruction": system, "input": parts,
                  "generation_config": gemini_generation_config()})
    text = "".join(c.get("text", "") for st in data.get("steps", []) if st.get("type") == "model_output"
                   for c in st.get("content", []) if c.get("type") == "text")
    if not text:
        u = data.get("usage") or {}
        raise AIError(f"Gemini returned no answer (status {data.get('status')}, "
                      f"{u.get('total_thought_tokens', 0)} thinking tokens). Lower GEMINI_THINKING_LEVEL.")
    u = data.get("usage") or {}
    return _json_from_text(text, "Gemini", need), {
        "model": settings.gemini_model, "input_tokens": u.get("total_input_tokens", 0),
        "output_tokens": u.get("total_output_tokens", 0) + u.get("total_thought_tokens", 0)}


# ------------------------------------------------------------------ Jev (TypeSafe decision model)

# A wall counts as drywall only above this Jev probability (the user's 85% rule).
DRYWALL_MIN_PROB = 0.85


def _conf(p: float) -> str:
    d = abs(p - 0.5)
    return "high" if d >= 0.4 else "medium" if d >= 0.25 else "low"


def ask_jev_types(legend: dict[str, str]) -> tuple[dict[str, float], dict]:
    """legend: {tag: legend line}. Returns {tag: probability the type has gypsum board} from Jev, text only."""
    tags = list(legend)
    state = "WALL TYPE LEGEND\n" + "\n".join(f"{t}: {legend[t]}" for t in tags)
    questions = {f"t{i}": {"type": "noul", "instructions": (
        f"Using the wall type legend, does wall type {t} have gypsum board (GWB, drywall, Type X, shaft liner) "
        "on at least one face? Furring with board on one face counts. Bare masonry, CMU, concrete, glass or "
        "curtain wall does not.")} for i, t in enumerate(tags)}
    data = _post("Jev", "https://api.typesafe.ai/v1/systemone",
                 {"Authorization": f"Bearer {settings.typesafe_api_key}"},
                 {"model": settings.jev_model, "state": state, "questions": questions})
    ans = data.get("answers") or {}
    probs = {t: float(ans[f"t{i}"]["noul"]) for i, t in enumerate(tags) if "noul" in (ans.get(f"t{i}") or {})}
    u = data.get("usage") or {}
    return probs, {"model": data.get("model", settings.jev_model),
                   "input_tokens": u.get("input_tokens", 0), "output_tokens": u.get("output_tokens", 0)}


JEV_BATCH = 4  # walls per Jev call; 8 hit Jev's max_tokens_exceeded, 4 leaves margin


def ask_jev(context: str, ids: list[int], tags: list[tuple[str, str]], images: list[bytes]) -> tuple[dict, dict]:
    """context: the wall list text. tags: [(tag, description)] of the project's wall types."""
    walls, usage = [], {"model": settings.jev_model, "input_tokens": 0, "output_tokens": 0}
    for k in range(0, len(ids), JEV_BATCH):
        res, u = _ask_jev_batch(context, ids[k:k + JEV_BATCH], tags, images)
        walls += res["walls"]
        usage["model"] = u["model"]
        usage["input_tokens"] += u["input_tokens"]
        usage["output_tokens"] += u["output_tokens"]
    return {"walls": walls}, usage


def _ask_jev_batch(context: str, ids: list[int], tags: list[tuple[str, str]], images: list[bytes]) -> tuple[dict, dict]:
    """One Jev call for a small batch of walls."""
    key = f"IMG_{uuid.uuid4().hex}"
    questions: dict = {}
    for i in ids:
        questions[f"w{i}_wall"] = {
            "type": "noul",
            "instructions": f"In {key}, is the coloured line labelled {i} a real wall or partition (not stairs, "
                            "casework, fixtures, furniture, door or window symbols, dimension or grid lines, text, "
                            "hatching or title block lines)?"}
        questions[f"w{i}_drywall"] = {
            "type": "noul",
            "instructions": f"In {key}, is wall {i} likely gypsum board / metal or wood stud drywall construction "
                            "(not masonry, concrete, curtain wall or glass)?"}
        if tags:
            crit = {t: (d or t)[:200] for t, d in tags}
            crit["none"] = "No listed wall type applies or it cannot be told"
            questions[f"w{i}_type"] = {"type": "choice", "instructions": f"Which wall type tag applies to wall {i}?",
                                       "criteria": crit}
    body = {"model": settings.jev_model, "state": f"{key}\n\n{context}", "questions": questions,
            "assets": {key: {"type": "image", "format": "png", "data_base64": _b64(images[0])}}}
    data = _post("Jev", "https://api.typesafe.ai/v1/systemone",
                 {"Authorization": f"Bearer {settings.typesafe_api_key}", "TypeSafe-Danger-Zone-Images": "true"}, body)
    ans = data.get("answers") or {}
    walls = []
    for i in ids:
        a = ans.get(f"w{i}_wall") or {}
        if "noul" not in a:
            continue
        p = float(a["noul"])
        pd = float((ans.get(f"w{i}_drywall") or {}).get("noul", p))
        t = ans.get(f"w{i}_type") or {}
        tag = t.get("choice") if t.get("choice") not in (None, "none") else None
        walls.append({"n": i, "is_wall": p >= 0.5, "is_drywall": p >= 0.5 and pd > DRYWALL_MIN_PROB, "type_tag": tag,
                      "confidence": _conf(p),
                      "reason": f"Wall probability {p:.2f}, drywall {pd:.2f}" + (f", type {tag}" if tag else "")})
    u = data.get("usage") or {}
    return {"walls": walls}, {"model": data.get("model", settings.jev_model),
                              "input_tokens": u.get("input_tokens", 0), "output_tokens": u.get("output_tokens", 0)}
