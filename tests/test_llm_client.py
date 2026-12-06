from __future__ import annotations

import json

import httpx
import pytest

from memory.llm import (
    LiteLLMHttpClient,
    LLMRateLimit,
    ModelConfig,
)
from memory.schemas import CallContext
from observability.usage import InMemoryUsageRecorder

CONFIG = ModelConfig(
    chat_model="qwen",
    embedding_model="embed",
    embedding_dim=8,
    context_window=4096,
    max_output_tokens=512,
)


def _client(handler, recorder=None):
    return LiteLLMHttpClient(
        "http://litellm:4000",
        api_key="sk-test",
        model_config=CONFIG,
        recorder=recorder,
        transport=httpx.MockTransport(handler),
    )


async def test_complete_records_usage_and_cost():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": "qwen",
                "choices": [
                    {"message": {"content": "ответ"}, "finish_reason": "stop"}
                ],
                "usage": {
                    "prompt_tokens": 11,
                    "completion_tokens": 3,
                    "total_tokens": 14,
                },
            },
            headers={"x-litellm-response-cost": "0.00042"},
        )

    recorder = InMemoryUsageRecorder()
    client = _client(handler, recorder)
    response = await client.complete(
        [{"role": "user", "content": "привет"}],
        context=CallContext(user_id="u1", conversation_id="c1", task_id="t1"),
    )
    await client.aclose()

    assert seen["path"] == "/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-test"
    assert seen["body"]["messages"][0]["content"] == "привет"
    assert response.content == "ответ"
    assert response.usage is not None
    assert response.usage.cost_usd == 0.00042
    assert recorder.items[0].total_tokens == 14
    assert recorder.items[0].conversation_id == "c1"


async def test_embed_returns_vectors():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/embeddings"
        body = json.loads(request.content)
        assert body["input"] == ["python"]
        return httpx.Response(
            200,
            json={
                "data": [{"index": 0, "embedding": [1, 0, 0, 0, 0, 0, 0, 0]}],
                "usage": {"total_tokens": 2},
            },
        )

    recorder = InMemoryUsageRecorder()
    client = _client(handler, recorder)
    vectors = await client.embed(["python"])
    await client.aclose()
    assert vectors == [[1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]]
    assert recorder.items[0].total_tokens == 2


async def test_rate_limit_is_mapped_and_recorded():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="too many requests")

    recorder = InMemoryUsageRecorder()
    client = _client(handler, recorder)
    with pytest.raises(LLMRateLimit):
        await client.complete([{"role": "user", "content": "hi"}])
    await client.aclose()
    assert recorder.items[0].status == "error"
    assert recorder.items[0].error_code == "rate_limit"


async def test_embedding_dimension_mismatch_is_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"data": [{"index": 0, "embedding": [1, 2, 3]}], "usage": {}},
        )

    client = _client(handler)
    with pytest.raises(Exception, match="Размерность"):
        await client.embed(["x"])
    await client.aclose()
