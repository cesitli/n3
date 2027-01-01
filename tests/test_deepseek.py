"""DeepSeek saglayicisi: cikti siniri, kesilen cevabin yeniden denenmesi, 429'da yeniden deneme (internetsiz)."""
import json

import httpx
import pytest

from app.config import Settings
from app.llm import deepseek
from app.llm.base import LLMError


def _provider(responses: list, seen: list) -> deepseek.DeepSeekProvider:
    p = deepseek.DeepSeekProvider(Settings(deepseek_api_key="x", deepseek_price_in_per_m=1.0,
                                           deepseek_price_out_per_m=2.0))
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        status, body = queue.pop(0)
        return httpx.Response(status, json=body)

    p._client = httpx.AsyncClient(base_url="https://deepseek.test", transport=httpx.MockTransport(handler))
    return p


def _ok(content: str, finish: str = "stop", tin: int = 100, tout: int = 50) -> tuple[int, dict]:
    return 200, {"model": "deepseek-flash", "choices": [{"message": {"content": content}, "finish_reason": finish}],
                 "usage": {"prompt_tokens": tin, "completion_tokens": tout}}


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def instant(_):
        return None
    monkeypatch.setattr(deepseek.asyncio, "sleep", instant)


async def test_sends_wide_token_limit_and_keeps_thinking_default():
    seen: list = []
    p = _provider([_ok('{"a": 1}')], seen)
    r = await p.complete_json("sys", "user", purpose="converse")
    assert json.loads(r.text) == {"a": 1}
    assert seen[0]["max_tokens"] == 8000 and seen[0]["model"] == "deepseek-flash"
    assert "thinking" not in seen[0] and "reasoning_effort" not in seen[0]   # dusunme saglayici varsayilaninda


async def test_pictures_are_sent_with_their_own_kind():
    seen: list = []
    p = _provider([_ok('{"a": 1}'), _ok('{"a": 1}')], seen)
    await p.complete_json("sys", "user", purpose="supply_look", image=[b"\xff\xd8\xff1", b"\x89PNG2"])
    await p.complete_json("sys", "user", purpose="scene", image=b"\x89PNG3")
    urls = [[x["image_url"]["url"].split(";")[0] for x in s["messages"][1]["content"] if x["type"] == "image_url"] for s in seen]
    assert urls == [["data:image/jpeg", "data:image/png"], ["data:image/png"]] and seen[0]["messages"][1]["content"][-1] == {"type": "text", "text": "user"}


async def test_truncated_answer_is_retried_once_and_tokens_summed():
    seen: list = []
    p = _provider([_ok('{"a": ', finish="length", tout=8000), _ok('{"a": 2}', tout=60)], seen)
    r = await p.complete_json("sys", "user", purpose="converse")
    assert json.loads(r.text) == {"a": 2}
    assert len(seen) == 2
    assert r.input_tokens == 200 and r.output_tokens == 8060
    assert r.cost_usd == pytest.approx((200 * 1.0 + 8060 * 2.0) / 1_000_000)


async def test_truncated_twice_raises_instead_of_half_json():
    p = _provider([_ok('{"a": ', finish="length"), _ok('{"b": ', finish="length")], [])
    with pytest.raises(LLMError, match="kesildi"):
        await p.complete_json("sys", "user", purpose="converse")


async def test_rate_limited_is_retried_once():
    seen: list = []
    p = _provider([(429, {"error": "busy"}), _ok('{"ok": true}')], seen)
    r = await p.complete_json("sys", "user", purpose="converse")
    assert json.loads(r.text) == {"ok": True} and len(seen) == 2


async def test_rate_limited_twice_raises():
    p = _provider([(429, {}), (429, {})], [])
    with pytest.raises(LLMError, match="HTTP 429"):
        await p.complete_json("sys", "user", purpose="converse")


async def test_auth_error_is_not_retried():
    seen: list = []
    p = _provider([(401, {})], seen)
    with pytest.raises(LLMError, match="HTTP 401"):
        await p.complete_json("sys", "user", purpose="converse")
    assert len(seen) == 1
