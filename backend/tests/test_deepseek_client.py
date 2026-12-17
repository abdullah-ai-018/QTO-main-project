import httpx
import pytest

from app.services.ai import llm, vision_providers as vp


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(vp.settings, "deepseek_api_key", "test-key")
    monkeypatch.setattr(vp.settings, "deepseek_model", "deepseek-flash")
    monkeypatch.setattr(vp.settings, "deepseek_base_url", "https://api.deepseek.test/")


def _reply(content, **extra):
    return {"model": "deepseek-flash", "choices": [{"message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 30}, **extra}


def test_success_sends_a_json_mode_chat_completion_and_maps_usage(monkeypatch):
    seen = {}

    def post(who, url, headers, body):
        seen.update(who=who, url=url, headers=headers, body=body)
        return _reply('{"answer": "WT-8 is a 2 hour partition.", "found": true}')

    monkeypatch.setattr(vp, "_post", post)
    answer, usage = vp.ask_deepseek("Answer with one JSON object.", "What is WT-8?", max_tokens=400)
    assert answer == {"answer": "WT-8 is a 2 hour partition.", "found": True}
    assert usage == {"model": "deepseek-flash", "calls": 1, "input_tokens": 120, "output_tokens": 30}
    assert seen["who"] == "DeepSeek"
    assert seen["url"] == "https://api.deepseek.test/chat/completions"
    assert seen["headers"] == {"Authorization": "Bearer test-key"}
    body = seen["body"]
    assert body["model"] == "deepseek-flash" and body["temperature"] == 0 and body["max_tokens"] == 400
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"] == [{"role": "system", "content": "Answer with one JSON object."},
                                {"role": "user", "content": "What is WT-8?"}]


def test_json_wrapped_in_prose_or_a_fence_is_still_parsed(monkeypatch):
    monkeypatch.setattr(vp, "_post", lambda *_: _reply('Here you go:\n```json\n{"found": false}\n```'))
    answer, _ = vp.ask_deepseek("json", "q")
    assert answer == {"found": False}


def test_usage_defaults_to_zero_tokens_and_the_configured_model(monkeypatch):
    monkeypatch.setattr(vp, "_post", lambda *_: {"choices": [{"message": {"content": "{}"}}]})
    answer, usage = vp.ask_deepseek("json", "q")
    assert answer == {}
    assert usage == {"model": "deepseek-flash", "calls": 1, "input_tokens": 0, "output_tokens": 0}


def test_a_missing_key_fails_before_any_request(monkeypatch):
    monkeypatch.setattr(vp.settings, "deepseek_api_key", "")
    monkeypatch.setattr(vp, "_post", lambda *_: pytest.fail("no request may be sent without a key"))
    with pytest.raises(llm.AIError, match="Set DEEPSEEK_API_KEY"):
        vp.ask_deepseek("json", "q")


def test_an_out_of_credit_account_gets_a_clear_message(monkeypatch):
    def respond(url, **kwargs):
        return httpx.Response(402, request=httpx.Request("POST", url), json={"error": {"message": "Insufficient Balance"}})

    monkeypatch.setattr(vp.httpx, "post", respond)
    with pytest.raises(llm.AIError, match="The DeepSeek account is out of credit."):
        vp.ask_deepseek("json", "q")


@pytest.mark.parametrize("status,message", [(401, "API key is not valid"), (429, "Rate limited by DeepSeek"),
                                            (500, "DeepSeek API error \\(500\\)")])
def test_other_http_failures_map_to_clear_errors(monkeypatch, status, message):
    monkeypatch.setattr(vp, "sleep", lambda delay: None)

    def respond(url, **kwargs):
        return httpx.Response(status, request=httpx.Request("POST", url), json={"error": "x"})

    monkeypatch.setattr(vp.httpx, "post", respond)
    with pytest.raises(llm.AIError, match=message):
        vp.ask_deepseek("json", "q")


@pytest.mark.parametrize("content", ["not json at all", "[1, 2, 3]", "", None])
def test_an_answer_that_is_not_a_json_object_is_rejected_with_usage(monkeypatch, content):
    monkeypatch.setattr(vp, "_post", lambda *_: _reply(content))
    with pytest.raises(llm.AIError, match="DeepSeek returned") as exc:
        vp.ask_deepseek("json", "q")
    assert exc.value.usage["input_tokens"] == 120


@pytest.mark.parametrize("data", [{"choices": []}, {"choices": None}, {}, {"choices": [{}]}, {"choices": ["x"]}])
def test_empty_or_malformed_choices_are_rejected(monkeypatch, data):
    monkeypatch.setattr(vp, "_post", lambda *_: data)
    with pytest.raises(llm.AIError, match="DeepSeek returned no answer"):
        vp.ask_deepseek("json", "q")



def test_assistant_deadline_cancels_slow_network_request(monkeypatch):
    import asyncio
    import time
    real_client = httpx.AsyncClient
    sent = []
    async def respond(request):
        sent.append(request.url.host)
        await asyncio.sleep(2)
        return httpx.Response(200, json={"ok": True})
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real_client(transport=transport, **kwargs))
    started = time.monotonic()
    with llm.request_deadline(.05):
        with pytest.raises(llm.AIError, match="timed out"):
            vp._post("test provider", "https://provider.invalid/v1", {}, {})
    assert time.monotonic() - started < 1
    assert sent == ["provider.invalid"]
    assert llm.remaining_time() is None


def test_assistant_deadline_does_not_retry_an_uncertain_paid_request(monkeypatch):
    real_client = httpx.AsyncClient
    sent = []
    async def respond(request):
        sent.append(request.url.host)
        return httpx.Response(503, json={"error": "temporarily unavailable"})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real_client(transport=httpx.MockTransport(respond), **kwargs))
    monkeypatch.setattr(vp, "sleep", lambda *args: pytest.fail("Assistant requests must not retry transport calls"))
    with llm.request_deadline(1):
        with pytest.raises(llm.AIError, match="503"):
            vp._post("test provider", "https://provider.invalid/v1", {}, {})
    assert len(sent) == 1


def test_expired_request_is_rejected_before_network_and_nested_deadlines_do_not_extend_it(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: pytest.fail("No network after deadline"))
    with llm.request_deadline(-1):
        with llm.request_deadline(60):
            with pytest.raises(llm.AIError, match="timed out"):
                vp._post("test provider", "https://provider.invalid/v1", {}, {})
    assert llm.remaining_time() is None
