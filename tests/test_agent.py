import asyncio
import json
import unittest
from dataclasses import replace

from agent_core.agent import Agent
from agent_core.contracts import (
    AgentRequest,
    AgentResult,
    Message,
    ToolCall,
    ToolDefinition,
    ToolResult,
)
from agent_core.errors import AgentError
from agent_core.interfaces import Completion
from agent_core.litellm import LiteLLMError
from agent_core.tools import ToolExecutor, ToolRegistry
from tests.mocks.components import (
    MockCompactor,
    MockContextManager,
    MockEventSink,
    MockLLMClient,
    MockMemory,
)
from tests.mocks.tools import MockToolHandler


class _BlockingModel(MockLLMClient):
    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.stopped = asyncio.Event()

    async def complete(self, messages, *, tools=(), traceparent=None):
        self.started.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.stopped.set()


class AgentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.request = AgentRequest("u1", "d1", "t1", "Проверь данные", "cli", workspace_id="w1")
        self.memory = MockMemory()
        self.context_manager = MockContextManager(MockCompactor())
        self.registry = ToolRegistry()
        self.events = MockEventSink()

    def agent(self, model, **options) -> Agent:
        return Agent(
            model, ToolExecutor(self.registry), memory=self.memory,
            context_manager=self.context_manager, events=self.events, **options,
        )

    def register(self, name, handler) -> None:
        self.registry.register(ToolDefinition(name, "Проверочный инструмент.", {"type": "object"}, handler))

    async def test_iteration_limit_preserves_completed_batch(self) -> None:
        handler = MockToolHandler(ToolResult(data="данные"))
        self.register("read", handler)
        first = Message("assistant", tool_calls=(ToolCall("a", "read", "{}"),))
        last = Message("assistant", tool_calls=(ToolCall("b", "read", "{}"),))
        model = MockLLMClient((Completion(first, "mock"), Completion(last, "mock")))

        result = await self.agent(model, max_iterations=2).run(self.request)

        self.assertEqual((result.status, result.error.code), ("failed", "iteration_limit"))
        self.assertEqual(len(model.completion_calls), 2)
        self.assertEqual(len(handler.calls), 1)
        batches = [batch for _, batch in self.memory.append_calls]
        self.assertEqual([len(batch) for batch in batches], [1, 2])
        self.assertEqual(batches[1][0], first)
        self.assertEqual(batches[1][1].tool_call_id, "a")

    async def test_checks_allowed_tools_both_before_and_after_completion(self) -> None:
        private = MockToolHandler(ToolResult(data="private"))
        public = MockToolHandler(ToolResult(data="public"))
        self.register("private", private)
        self.register("public", public)
        model = MockLLMClient((
            Completion(Message("assistant", tool_calls=(
                ToolCall("blocked", "private", "{}"), ToolCall("available", "public", "{}"),
            )), "mock"),
            Completion(Message("assistant", "Готово"), "mock"),
        ))

        result = await self.agent(model, allowed_names={"public"}).run(self.request)

        self.assertEqual(result, AgentResult("completed", content="Готово"))
        self.assertEqual([definition.name for definition in model.completion_calls[0][1]], ["public"])
        self.assertEqual(private.calls, [])
        self.assertEqual(len(public.calls), 1)
        replies = model.completion_calls[1][0][-2:]
        self.assertEqual(replies[0].tool_call_id, "blocked")
        self.assertEqual(json.loads(replies[0].content)["error"]["code"], "tool_not_allowed")
        self.assertEqual(json.loads(replies[1].content)["data"], "public")

    async def test_context_limit_stops_before_requesting_model(self) -> None:
        class OversizedContext:
            async def prepare(self, request, context):
                raise AgentError("context_limit", "Контекст превышает лимит модели.")

        self.context_manager = OversizedContext()
        model = MockLLMClient()
        result = await self.agent(model).run(self.request)

        self.assertEqual((result.status, result.error.code), ("failed", "context_limit"))
        self.assertEqual(model.completion_calls, [])
        self.assertEqual(len(self.memory.append_calls), 1)

    async def test_llm_failure_is_returned_with_stable_code(self) -> None:
        model = MockLLMClient((LiteLLMError("llm_unavailable", "LiteLLM временно недоступен."),))

        result = await self.agent(model).run(self.request)

        self.assertEqual((result.status, result.error.code), ("failed", "llm_unavailable"))
        self.assertEqual(self.events.events[-1].details["error_code"], "llm_unavailable")

    async def test_unexpected_error_does_not_expose_exception_details(self) -> None:
        model = MockLLMClient((RuntimeError("private diagnostic detail"),))

        result = await self.agent(model).run(self.request)

        self.assertEqual((result.status, result.error.code), ("failed", "internal_error"))
        self.assertNotIn("private diagnostic detail", result.error.message)

    async def test_precancelled_and_invalid_requests_do_not_touch_memory(self) -> None:
        model = MockLLMClient()
        agent = self.agent(model)
        event = asyncio.Event()
        event.set()

        cancelled = await agent.run(self.request, cancel_event=event)
        invalid = await agent.run(replace(self.request, message=" "))

        self.assertEqual(cancelled, AgentResult("cancelled"))
        self.assertEqual((invalid.status, invalid.error.code), ("failed", "invalid_request"))
        self.assertEqual(self.memory.append_calls, [])
        self.assertEqual(model.completion_calls, [])

    async def test_cancel_event_interrupts_active_model_request(self) -> None:
        model = _BlockingModel()
        event = asyncio.Event()
        task = asyncio.create_task(self.agent(model).run(self.request, cancel_event=event))
        await asyncio.wait_for(model.started.wait(), 1)
        event.set()

        self.assertEqual(await asyncio.wait_for(task, 1), AgentResult("cancelled"))
        self.assertTrue(model.stopped.is_set())
        self.assertEqual(self.events.events[-1].details["status"], "cancelled")

    async def test_cancel_before_saving_final_answer(self) -> None:
        class CancelOnCompletion(MockEventSink):
            def emit(self, event):
                super().emit(event)
                if event.kind == "completion":
                    event.context.cancel_event.set()

        self.events = CancelOnCompletion()
        model = MockLLMClient((Completion(Message("assistant", "Готово"), "mock"),))

        result = await self.agent(model).run(self.request)

        self.assertEqual(result, AgentResult("cancelled"))
        self.assertEqual([batch for _, batch in self.memory.append_calls], [
            (Message("user", self.request.message),),
        ])

    async def test_task_cancellation_propagates_to_worker(self) -> None:
        model = _BlockingModel()
        event = asyncio.Event()
        task = asyncio.create_task(self.agent(model).run(self.request, cancel_event=event))
        await asyncio.wait_for(model.started.wait(), 1)
        task.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(event.is_set())
        self.assertTrue(model.stopped.is_set())

    async def test_cancel_active_tool_keeps_only_complete_history_batches(self) -> None:
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def running(arguments, context):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        later = MockToolHandler(ToolResult())
        self.register("running", running)
        self.register("later", later)
        model = MockLLMClient((Completion(Message("assistant", tool_calls=(
            ToolCall("a", "running", "{}"), ToolCall("b", "later", "{}"),
        )), "mock"),))
        event = asyncio.Event()
        task = asyncio.create_task(self.agent(model).run(self.request, cancel_event=event))
        await asyncio.wait_for(started.wait(), 1)
        event.set()

        self.assertEqual(await asyncio.wait_for(task, 1), AgentResult("cancelled"))
        self.assertTrue(stopped.is_set())
        self.assertEqual(later.calls, [])
        self.assertEqual([batch for _, batch in self.memory.append_calls], [
            (Message("user", self.request.message),),
        ])

    async def test_parallel_runs_keep_user_history_separate(self) -> None:
        class EchoModel(MockLLMClient):
            async def complete(self, messages, *, tools=(), traceparent=None):
                await asyncio.sleep(0)
                return Completion(Message("assistant", messages[-1].content), "mock")

        agent = self.agent(EchoModel())
        second = replace(self.request, user_id="u2", task_id="t2", message="Другой запрос")

        first_result, second_result = await asyncio.gather(agent.run(self.request), agent.run(second))

        self.assertEqual(first_result.content, self.request.message)
        self.assertEqual(second_result.content, second.message)
        contexts = [event.context for event in self.events.events if event.kind == "started"]
        self.assertEqual([context.user_id for context in contexts], ["u1", "u2"])
        self.assertEqual(await self.memory.history(contexts[0]), (
            Message("user", self.request.message), Message("assistant", self.request.message),
        ))
        self.assertEqual(await self.memory.history(contexts[1]), (
            Message("user", second.message), Message("assistant", second.message),
        ))
