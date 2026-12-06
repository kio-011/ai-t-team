import asyncio
import json
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, call, patch

import httpx

from agent_core.contracts import ExecutionContext, Message, ToolCall, ToolDefinition, ToolResult
from agent_core.interfaces import LLMClient, TokenUsage
from agent_core.litellm import LiteLLMClient, LiteLLMConfig, LiteLLMError
from agent_core.tools import ToolExecutor, ToolRegistry
from tests.mocks.tools import MockToolHandler


def _text_response(content="Готово", **fields):
    return {
        "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        **fields,
    }


class LiteLLMTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = LiteLLMConfig(
            "https://gateway.test",
            chat_model="chat-route",
            embedding_model="embedding-route",
            api_key="fixture-proxy-key",
        )
        self.prompt = (Message("user", "Прочитай проект"),)
        self.traceparent = "00-11111111111111111111111111111111-2222222222222222-01"

    def client(self, handler, **config):
        http = httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            auth=("fixture-user", "fixture-password"),
            follow_redirects=True,
        )
        self.addAsyncCleanup(http.aclose)
        return LiteLLMClient(http, replace(self.config, **config))

    async def test_complete_returns_text_and_usage(self):
        def gateway(request):
            self.assertEqual(request.method, "POST")
            self.assertEqual(str(request.url), "https://gateway.test/v1/chat/completions")
            self.assertEqual(request.headers["Authorization"], "Bearer fixture-proxy-key")
            self.assertEqual(request.headers["traceparent"], self.traceparent)
            self.assertEqual(json.loads(request.content), {
                "model": "chat-route",
                "messages": [{"role": "user", "content": "Прочитай проект"}],
                "stream": False,
            })
            return httpx.Response(200, json=_text_response(
                "Проект прочитан",
                model="served-model",
                usage={"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
            ))

        llm: LLMClient = self.client(gateway)
        result = await llm.complete(self.prompt, traceparent=self.traceparent)

        self.assertEqual(result.message, Message("assistant", "Проект прочитан"))
        self.assertEqual(result.model, "served-model")
        self.assertEqual(result.usage, TokenUsage(10, 4, 14))
        self.assertEqual(result.finish_reason, "stop")

    async def test_complete_preserves_native_tool_calls_and_linked_results(self):
        handler = MockToolHandler(ToolResult(data={"files": []}))
        tool = ToolDefinition("files", "Список файлов.", {"type": "object"}, handler)
        registry = ToolRegistry()
        registry.register(tool)
        available = registry.definitions()
        context = ExecutionContext("user", "dialog", "task", "cli", asyncio.Event())
        executor = ToolExecutor(registry)
        call_list = [
            {"id": "call-1", "type": "function", "function": {"name": "files", "arguments": "{}"}},
            {"id": "call-2", "type": "function", "function": {"name": "files", "arguments": "{"}},
        ]
        requests = []

        def gateway(request):
            payload = json.loads(request.content)
            requests.append(payload)
            self.assertEqual(payload["tools"], [{
                "type": "function",
                "function": {
                    "name": tool.name, "description": tool.description, "parameters": tool.parameters,
                },
            }])
            self.assertEqual(payload["tool_choice"], "auto")
            if len(requests) == 1:
                return httpx.Response(200, json={
                    "choices": [{
                        "message": {"role": "assistant", "content": None, "tool_calls": call_list},
                        "finish_reason": "tool_calls",
                    }],
                })
            return httpx.Response(200, json=_text_response())

        llm = self.client(gateway)
        first = await llm.complete(self.prompt, tools=available)
        self.assertEqual(first.message.tool_calls, (
            ToolCall("call-1", "files", "{}"), ToolCall("call-2", "files", "{"),
        ))
        self.assertIsNone(first.usage)
        self.assertEqual(first.model, llm.chat_model)
        tool_messages = await executor.execute_many(
            first.message.tool_calls, context, allowed_names={tool.name},
        )
        final = await llm.complete((*self.prompt, first.message, *tool_messages), tools=available)

        self.assertEqual(requests[1]["messages"][1]["tool_calls"], call_list)
        answers = requests[1]["messages"][2:]
        self.assertEqual([msg["tool_call_id"] for msg in answers], ["call-1", "call-2"])
        self.assertEqual(json.loads(answers[0]["content"])["data"], {"files": []})
        self.assertEqual(json.loads(answers[1]["content"])["error"]["code"], "invalid_arguments")
        self.assertEqual(final.message.content, "Готово")
        self.assertEqual(handler.calls, [({}, context)])

    async def test_embed_uses_separate_alias_and_restores_input_order(self):
        def gateway(request):
            self.assertEqual(str(request.url), "https://gateway.test/proxy/v1/embeddings")
            self.assertEqual(json.loads(request.content), {
                "model": "embedding-route", "input": ["первый", "второй"],
            })
            return httpx.Response(200, json={
                "model": "served-embedding",
                "usage": {"prompt_tokens": 6, "total_tokens": 6},
                "data": [
                    {"index": 1, "embedding": [0.0, 1.0]},
                    {"index": 0, "embedding": [1.0, 0.0]},
                ],
            })

        result = await self.client(gateway, base_url="https://gateway.test/proxy/v1/").embed(
            ("первый", "второй"),
        )
        self.assertEqual(result.vectors, ((1.0, 0.0), (0.0, 1.0)))
        self.assertEqual(result.model, "served-embedding")
        self.assertEqual(result.usage, TokenUsage(6, 0, 6))

    async def test_configured_aliases_route_both_requests(self):
        requests = []

        def gateway(request):
            self.assertEqual(request.headers["Authorization"], "Bearer fixture-shared-key")
            requests.append((str(request.url), json.loads(request.content)["model"]))
            if request.url.path == "/v1/embeddings":
                return httpx.Response(200, json={
                    "data": [{"index": 0, "embedding": [0.0] * 768}],
                })
            return httpx.Response(200, json=_text_response())

        config = LiteLLMConfig.from_env({
            "LITELLM_BASE_URL": "http://localhost:4000",
            "LITELLM_API_KEY": "fixture-shared-key",
            "LITELLM_CHAT_MODEL": "qwen2.5:7b-instruct",
            "LITELLM_EMBEDDING_MODEL": "nomic-embed-text",
            "LITELLM_TIMEOUT_SECONDS": "120",
        })
        async with httpx.AsyncClient(transport=httpx.MockTransport(gateway)) as http:
            llm = LiteLLMClient(http, config)
            completion = await llm.complete(self.prompt)
            embedding = await llm.embed(("Тест",))

        self.assertEqual(requests, [
            ("http://localhost:4000/v1/chat/completions", "qwen2.5:7b-instruct"),
            ("http://localhost:4000/v1/embeddings", "nomic-embed-text"),
        ])
        self.assertEqual(completion.model, "qwen2.5:7b-instruct")
        self.assertEqual(embedding.model, "nomic-embed-text")
        self.assertEqual(len(embedding.vectors[0]), 768)

    async def test_embedding_alias_and_nonempty_input_are_required(self):
        def gateway(request):
            self.fail("Некорректный запрос не должен дойти до прокси")

        with self.assertRaises(LiteLLMError) as ctx:
            await self.client(gateway, embedding_model=None).embed(("текст",))
        self.assertEqual(ctx.exception.info.code, "llm_configuration")

        with self.assertRaises(LiteLLMError) as ctx:
            await self.client(gateway).embed(())
        self.assertEqual(ctx.exception.info.code, "invalid_embedding_input")

    async def test_embed_rejects_invalid_vectors(self):
        cases = (
            [{"index": 0, "embedding": [1]}, {"index": 0, "embedding": [2]}],
            [{"index": 0, "embedding": [1]}, {"index": 1, "embedding": [2, 3]}],
            [{"index": 0, "embedding": [1]}, {"index": 1, "embedding": [True]}],
        )
        for data in cases:
            with self.subTest(data=data):
                def gateway(request, *, data=data):
                    return httpx.Response(200, json={"data": data})

                with self.assertRaises(LiteLLMError) as ctx:
                    await self.client(gateway).embed(("a", "b"))
                self.assertEqual(ctx.exception.info.code, "llm_invalid_response")

    async def test_retries_a_rate_limit_using_retry_after(self):
        requests = []

        def gateway(request):
            requests.append(request)
            if len(requests) == 1:
                return httpx.Response(429, headers={"Retry-After": "2"})
            return httpx.Response(200, json=_text_response())

        with patch("agent_core.litellm.sleep", new_callable=AsyncMock) as delay:
            result = await self.client(gateway).complete(self.prompt)
            delay.assert_awaited_once_with(2.0)
        self.assertEqual(len(requests), 2)
        self.assertEqual(result.message.content, "Готово")

    async def test_retries_server_errors_with_bounded_backoff(self):
        requests = []

        def gateway(request):
            requests.append(request)
            return httpx.Response(503)

        with patch("agent_core.litellm.sleep", new_callable=AsyncMock) as delay:
            with self.assertRaises(LiteLLMError) as ctx:
                await self.client(gateway, max_retries=2).complete(self.prompt)
            self.assertEqual(delay.await_args_list, [call(0.25), call(0.5)])
        self.assertEqual(ctx.exception.info.code, "llm_unavailable")
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(len(requests), 3)

    async def test_long_retry_after_returns_error_without_retrying_early(self):
        requests = []

        def gateway(request):
            requests.append(request)
            return httpx.Response(429, headers={"Retry-After": "60"})

        with patch("agent_core.litellm.sleep", new_callable=AsyncMock) as delay:
            with self.assertRaises(LiteLLMError) as ctx:
                await self.client(gateway).complete(self.prompt)
            delay.assert_not_awaited()
        self.assertEqual(ctx.exception.info.code, "llm_rate_limit")
        self.assertEqual(ctx.exception.retry_after, 60.0)
        self.assertEqual(len(requests), 1)

    async def test_auth_budget_and_context_errors_are_sanitized_and_final(self):
        cases = (
            (401, "invalid_api_key", "llm_auth"),
            (422, "budget_exceeded", "llm_budget"),
            (429, "insufficient_quota", "llm_budget"),
            (400, "context_length_exceeded", "context_limit"),
        )
        for status, provider_code, expected in cases:
            with self.subTest(status=status, provider_code=provider_code):
                requests = []

                def gateway(request, *, requests=requests, status=status, provider_code=provider_code):
                    requests.append(request)
                    return httpx.Response(status, json={
                        "error": {"type": provider_code, "message": "fixture-secret"},
                    })

                with self.assertRaises(LiteLLMError) as ctx:
                    await self.client(gateway).complete(self.prompt)
                self.assertEqual(ctx.exception.info.code, expected)
                self.assertEqual(ctx.exception.status_code, status)
                self.assertNotIn("fixture-secret", str(ctx.exception))
                self.assertEqual(len(requests), 1)

    async def test_invalid_and_incomplete_responses_have_distinct_codes(self):
        cases = (
            (httpx.Response(200, text="<html>"), "llm_invalid_response"),
            (httpx.Response(200, json={"choices": []}), "llm_invalid_response"),
            (httpx.Response(200, json=_text_response(
                usage={"prompt_tokens": -1},
            )), "llm_invalid_response"),
            (httpx.Response(200, json={
                "choices": [{
                    "message": {"role": "assistant", "content": "Незавершённый текст"},
                    "finish_reason": "length",
                }],
            }), "llm_incomplete"),
        )
        for response, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(LiteLLMError) as ctx:
                    await self.client(lambda request, response=response: response).complete(self.prompt)
                self.assertEqual(ctx.exception.info.code, code)

    async def test_request_timeout_cancels_waiting_transport(self):
        stopped = asyncio.Event()

        async def gateway(request):
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        with self.assertRaises(LiteLLMError) as ctx:
            await self.client(gateway, timeout=0.01, max_retries=0).complete(self.prompt)
        self.assertEqual(ctx.exception.info.code, "llm_timeout")
        self.assertTrue(stopped.is_set())

    async def test_cancellation_propagates_to_transport(self):
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def gateway(request):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        task = asyncio.create_task(self.client(gateway).complete(self.prompt))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(stopped.is_set())

    async def test_rejects_redirects_outside_configured_endpoint(self):
        requests = []

        def gateway(request):
            requests.append(request)
            return httpx.Response(307, headers={"Location": "https://other.test/v1/chat/completions"})

        with self.assertRaises(LiteLLMError) as ctx:
            await self.client(gateway).complete(self.prompt)
        self.assertEqual(ctx.exception.status_code, 307)
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].url.host, "gateway.test")


class LiteLLMConfigTests(unittest.TestCase):
    def test_from_env_reads_aliases_and_keeps_secret_out_of_repr(self):
        config = LiteLLMConfig.from_env({
            "LITELLM_BASE_URL": "http://localhost:4000",
            "LITELLM_CHAT_MODEL": "chat-alias",
            "LITELLM_EMBEDDING_MODEL": "embed-alias",
            "LITELLM_API_KEY": "fixture-secret",
            "LITELLM_TIMEOUT_SECONDS": "3.5",
            "LITELLM_MAX_RETRIES": "2",
        })
        self.assertEqual((config.chat_model, config.embedding_model), ("chat-alias", "embed-alias"))
        self.assertEqual((config.timeout, config.max_retries), (3.5, 2))
        self.assertEqual(config.api_key, "fixture-secret")
        self.assertNotIn("fixture-secret", repr(config))

    def test_from_env_uses_defaults_when_only_chat_model_is_configured(self):
        config = LiteLLMConfig.from_env({"LITELLM_CHAT_MODEL": "chat"})
        self.assertEqual(config.base_url, "http://127.0.0.1:4000/v1")
        self.assertEqual(config.chat_model, "chat")
        self.assertIsNone(config.api_key)
        self.assertIsNone(config.embedding_model)
        self.assertEqual((config.timeout, config.max_retries), (30, 1))

    def test_rejects_unsafe_urls_and_invalid_timeouts(self):
        for url in ("file:///tmp/proxy", "https://user:pass@gateway.test", "https://gateway.test?key=a"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                LiteLLMConfig(url, "chat")
        with self.assertRaises(ValueError):
            LiteLLMConfig("https://gateway.test", "chat", timeout=float("inf"))
