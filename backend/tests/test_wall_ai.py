"""Offline tests for Gemini transport response handling."""

import pytest

from app.services.ai import vision_providers as vp
from app.services.ai.vision_providers import AIError, _json_from_text

def test_model_json_in_prose_or_fence_is_read():
    assert _json_from_text('Sure!\n```json\n{"walls": [{"n": 1}]}\n```', "X")["walls"] == [{"n": 1}]
    with pytest.raises(AIError, match="invalid JSON"):
        _json_from_text("no json here", "X")
    with pytest.raises(AIError, match="wrong shape"):
        _json_from_text('{"answer": 1}', "X")


@pytest.mark.parametrize("partial", ["", '{"walls": [{"n": 1}]}'])
def test_gemini_retries_incomplete_response_and_accounts_for_both_calls(monkeypatch, partial):
    seen = []
    monkeypatch.setattr(vp.settings, "gemini_model", "gemini-4-hydrogen")

    def post(_who, _url, _headers, body):
        seen.append(body["generation_config"])
        text = partial if len(seen) == 1 else '{"walls": [{"n": 2}]}'
        return {"status": "incomplete" if len(seen) == 1 else "completed",
                "steps": [{"type": "model_output", "content": [{"type": "text", "text": text}]}],
                "usage": {"total_input_tokens": 10, "total_output_tokens": 5, "total_thought_tokens": 20}}

    monkeypatch.setattr(vp, "_post", post)
    answer, usage = vp.ask_gemini("system", "prompt", {}, [])
    assert answer == {"walls": [{"n": 2}]}
    assert seen == [{"max_output_tokens": 32768}, {"max_output_tokens": 65536, "thinking_level": "medium"}]
    assert usage == {"model": "gemini-4-hydrogen", "calls": 2, "input_tokens": 20, "output_tokens": 50}


def test_gemini_reports_token_limit_after_one_retry(monkeypatch):
    seen = []

    def post(_who, _url, _headers, body):
        seen.append(body["generation_config"])
        return {"status": "incomplete"}

    monkeypatch.setattr(vp, "_post", post)
    with pytest.raises(vp.GeminiOutputLimit, match="response token limit twice") as exc:
        vp.ask_gemini("system", "prompt", {}, [])
    assert len(seen) == exc.value.usage["calls"] == 2


def test_gemini_uses_native_json_response_mode_without_storing_drawing(monkeypatch):
    schema = {"type": "object", "properties": {"walls": {"type": "array"}}}

    def post(who, url, headers, body):
        assert who == "Gemini" and url.endswith("/v1beta/interactions")
        assert headers["Api-Revision"] == "2026-05-20"
        assert body["store"] is False
        assert body["response_format"] == {"type": "text", "mime_type": "application/json", "schema": schema}
        return {"status": "completed", "steps": [{"type": "model_output",
                "content": [{"type": "text", "text": '{"walls": []}'}]}]}

    monkeypatch.setattr(vp, "_post", post)
    assert vp.ask_gemini("system", "prompt", schema, [b"white drawing"])[0] == {"walls": []}
