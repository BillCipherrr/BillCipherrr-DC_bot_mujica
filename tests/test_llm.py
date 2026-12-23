import asyncio
import json
import logging

import aiohttp
import pytest

from services import llm

SECRET = "這是成員的私人對話"


def _body(data='{"questions": []}', finish="STOP", **usage):
    return {
        "candidates": [{
            "finishReason": finish,
            "content": {"parts": [{"text": "想一想", "thought": True}, {"text": data}]},
        }],
        "usageMetadata": {"promptTokenCount": 60_000, "candidatesTokenCount": 3_000, "thoughtsTokenCount": 2_000} | usage,
    }


@pytest.fixture
def api(monkeypatch):
    """依序回傳準備好的結果，並記錄每次的請求。"""
    calls, outcomes = [], []

    async def post(url, headers, payload):
        await asyncio.sleep(0)
        calls.append((url, headers, payload))
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setenv("GEMINI_API_KEY", "secret-key")
    monkeypatch.setattr(llm, "_post", post)
    monkeypatch.setattr(llm, "RETRY_DELAY", 0)
    post.calls, post.outcomes = calls, outcomes
    return post


def _generate():
    return llm.generate_json("系統提示", SECRET, {"type": "object"})


async def test_returns_parsed_json_and_estimated_cost(api):
    api.outcomes.append((200, _body()))
    result = await _generate()
    assert result.data == {"questions": []}
    assert result.cost == pytest.approx(0.06 * 1.5 + 0.005 * 7.5)
    url, headers, payload = api.calls[0]
    assert "gemini-3.8-flash:generateContent" in url and "secret-key" not in url
    assert headers == {"x-goog-api-key": "secret-key"}
    assert payload["store"] is False


async def test_model_can_be_changed(api, monkeypatch):
    monkeypatch.setenv("QUIZ_MODEL", "gemini-3.5-flash-lite")
    api.outcomes.append((200, _body()))
    await _generate()
    assert "/gemini-3.5-flash-lite:" in api.calls[0][0]


@pytest.mark.parametrize("first", [(503, {}), aiohttp.ClientConnectionError()])
async def test_temporary_failure_is_retried_once(api, first):
    api.outcomes += [first, (200, _body())]
    assert (await _generate()).data == {"questions": []}


@pytest.mark.parametrize("outcomes, message, calls", [
    ([(429, {"error": {"status": "RESOURCE_EXHAUSTED"}})], "額度", 1),
    ([(402, {})], "額度", 1),
    ([(400, {"error": {"status": "INVALID_ARGUMENT", "message": SECRET}})], "設定有誤", 1),
    ([(500, {}), (500, {})], "暫時無法使用", 2),
    ([asyncio.TimeoutError()], "逾時", 1),  # 逾時可能已經計費，不重試
    ([(200, _body(finish="SAFETY"))], "無法用這段對話", 1),
    ([(200, {"promptFeedback": {"blockReason": "SAFETY"}})], "無法用這段對話", 1),
    ([(200, _body(data=SECRET))], "格式有誤", 1),
])
async def test_failures_are_explained_without_logging_content(api, caplog, outcomes, message, calls):
    api.outcomes += outcomes
    with caplog.at_level(logging.DEBUG), pytest.raises(llm.LLMError, match=message):
        await _generate()
    assert len(api.calls) == calls
    assert caplog.records
    assert SECRET not in caplog.text and "secret-key" not in caplog.text


async def test_failed_output_still_reports_its_cost(api):
    api.outcomes.append((200, _body(finish="MAX_TOKENS")))
    with pytest.raises(llm.LLMError) as error:
        await _generate()
    assert error.value.cost > 0


async def test_request_is_sent_and_read_over_http(monkeypatch, tmp_path):
    """用真正的 aiohttp 伺服器確認 _post；走 unix socket，不碰網路。"""
    from aiohttp import web

    async def handler(request):
        assert request.headers["x-goog-api-key"] == "k"
        return web.Response(text=json.dumps({"got": await request.json()}), content_type="text/plain")

    app = web.Application()
    app.router.add_post("/x", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    path = str(tmp_path / "s")
    await web.UnixSite(runner, path).start()
    original = aiohttp.ClientSession
    monkeypatch.setattr(
        aiohttp, "ClientSession", lambda **kw: original(connector=aiohttp.UnixConnector(path=path), **kw)
    )
    try:
        assert await llm._post("http://localhost/x", {"x-goog-api-key": "k"}, {"a": 1}) == (200, {"got": {"a": 1}})
        assert (await llm._post("http://localhost/missing", {}, {}))[0] == 404
    finally:
        await runner.cleanup()
