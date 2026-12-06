import asyncio
import json
import unittest
from dataclasses import replace

from agent_core.agent import Agent
from agent_core.contracts import (
    AgentRequest,
    AgentResult,
    ExecutionContext,
    Message,
    ToolCall,
    ToolResult,
)
from agent_core.interfaces import Completion, EmbeddingResult, TokenUsage
from agent_core.tools import ToolExecutor, ToolRegistry
from tests.mocks.components import (
    MockCompactor,
    MockContextManager,
    MockEventSink,
    MockInstructionLoader,
    MockLLMClient,
    MockMemory,
)
from tests.mocks.tools import MockToolHandler, mock_tool_definitions


class CoreMocksTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.context = ExecutionContext(
            user_id="user-1",
            conversation_id="dialog-1",
            task_id="task-1",
            source="web",
            cancel_event=asyncio.Event(),
            workspace_id="workspace-1",
            traceparent="00-11111111111111111111111111111111-2222222222222222-01",
        )

    async def test_agent_rebuilds_context_and_saves_tool_rounds(self) -> None:
        registry = ToolRegistry()
        for tool in mock_tool_definitions():
            registry.register(tool)
        read = ToolCall("call-1", "filesystem__read_file", '{"path":"notes.txt"}')
        search = ToolCall("call-2", "web_search", '{"query":"проект"}')
        first_turn = Message("assistant", tool_calls=(read,))
        second_turn = Message("assistant", tool_calls=(search,))
        answer = Message("assistant", "Файл и результаты поиска получены.")
        model = MockLLMClient((
            Completion(first_turn, "mock-chat", TokenUsage(8, 2, 10)),
            Completion(second_turn, "mock-chat"),
            Completion(answer, "mock-chat"),
        ))
        memory = MockMemory({("user-1", "workspace-1"): ("Памятка команды",)})
        loader = MockInstructionLoader({
            "workspace-1": ("Инструкции AGENTS.md", "Сведения о SKILL.md"),
        })
        compacted = Message("assistant", "Краткая история диалога")
        compactor = MockCompactor((compacted,))
        events = MockEventSink()
        agent = Agent(
            model, ToolExecutor(registry), memory=memory,
            context_manager=MockContextManager(compactor), instructions=loader,
            events=events, max_iterations=3,
        )
        previous = Message("user", "Предыдущий запрос")
        await memory.append(self.context, (previous,))
        query = "Прочитай notes.txt и поищи сведения о проекте"
        user = Message("user", query)
        request = AgentRequest(
            "user-1", "dialog-1", "task-1", query, "web",
            workspace_id="workspace-1", traceparent=self.context.traceparent,
        )

        result = await agent.run(request, cancel_event=self.context.cancel_event)

        self.assertEqual(result, AgentResult("completed", content=answer.content))
        runtime_context = events.events[0].context
        self.assertEqual(runtime_context, self.context)
        self.assertEqual(loader.calls, [runtime_context] * 3)
        self.assertEqual(compactor.calls, [((previous,), model.chat_model, runtime_context)] * 3)
        first_messages, offered_tools, traceparent = model.completion_calls[0]
        self.assertEqual(
            first_messages,
            (
                Message("system", "Инструкции AGENTS.md"),
                Message("system", "Сведения о SKILL.md"),
                Message("user", "Справка из памяти\nПамятка команды"),
                compacted,
                user,
            ),
        )
        self.assertEqual(offered_tools, registry.definitions())
        self.assertEqual(traceparent, self.context.traceparent)

        history = await memory.history(self.context)
        first_reply, second_reply = history[3], history[5]
        self.assertEqual([first_reply.tool_call_id, second_reply.tool_call_id], [read.id, search.id])
        self.assertEqual(json.loads(first_reply.content)["data"]["path"], "notes.txt")
        self.assertIn("results", json.loads(second_reply.content)["data"])
        self.assertEqual(history, (previous, user, first_turn, first_reply, second_turn, second_reply, answer))
        self.assertEqual(
            [batch for _, batch in memory.append_calls],
            [(previous,), (user,), (first_turn, first_reply), (second_turn, second_reply), (answer,)],
        )
        self.assertEqual(model.completion_calls[1][0][-2:], (first_turn, first_reply))
        self.assertEqual(model.completion_calls[2][0][-4:], (first_turn, first_reply, second_turn, second_reply))
        self.assertEqual(events.events[-1].details["status"], "completed")
        self.assertIs(events.events[-1].context, runtime_context)

    async def test_memory_respects_scope_and_shares_history_between_channels(self) -> None:
        memory = MockMemory({("user-1", "workspace-1"): ("Тестовая запись",)})
        message = Message("user", "Тест")
        await memory.append(self.context, (message,))

        cli = replace(self.context, source="cli")
        other_user = replace(self.context, user_id="user-2")
        other_dialog = replace(self.context, conversation_id="dialog-2")
        other_workspace = replace(self.context, workspace_id="workspace-2")
        self.assertEqual(await memory.history(cli), (message,))
        self.assertEqual(await memory.history(other_user), ())
        self.assertEqual(await memory.history(other_dialog), ())
        self.assertEqual(await memory.recall("Тест", self.context), ("Тестовая запись",))
        self.assertEqual(await memory.recall("Тест", other_user), ())
        self.assertEqual(await memory.recall("Тест", other_workspace), ())

    async def test_model_returns_scripted_embeddings_and_errors(self) -> None:
        expected = EmbeddingResult(((1.0, 0.0), (0.0, 1.0)), "mock-embed")
        model = MockLLMClient((TimeoutError("mock timeout"),), embeddings=(expected,))
        result = await model.embed(("первый", "второй"), traceparent=self.context.traceparent)

        self.assertEqual(result, expected)
        self.assertEqual(model.embedding_calls, [(("первый", "второй"), self.context.traceparent)])
        with self.assertRaises(TimeoutError):
            await model.complete((Message("user", "Запрос"),))
        with self.assertRaises(AssertionError):
            await model.complete((Message("user", "Лишний вызов"),))

    async def test_each_tool_fixture_returns_structured_data(self) -> None:
        cases = {
            "filesystem__read_file": ({"path": "notes.txt"}, "content"),
            "filesystem__write_file": ({"path": "notes.txt", "content": "Текст"}, "written"),
            "shell__run": ({"command": "test-command"}, "exit_code"),
            "web_search": ({"query": "университет"}, "results"),
            "calendar__list_events": ({}, "events"),
            "external_calendar__list_events": ({}, "events"),
            "reminders__create": (
                {"text": "Встреча", "due_at": "2030-01-15T10:00:00Z"}, "reminder_id",
            ),
        }
        tools = mock_tool_definitions()
        self.assertEqual({tool.name for tool in tools}, set(cases))
        for tool in tools:
            with self.subTest(tool=tool.name):
                arguments, expected_field = cases[tool.name]
                self.assertEqual(tool.parameters["required"], list(arguments))
                result = await tool.handler(arguments, self.context)
                self.assertIsNone(result.error)
                self.assertIn(expected_field, result.data)

    async def test_tool_fixture_uses_cancellation_signal(self) -> None:
        handler = MockToolHandler(ToolResult(data={"ready": True}))
        self.context.cancel_event.set()

        with self.assertRaises(asyncio.CancelledError):
            await handler({}, self.context)
        self.assertEqual(handler.calls, [])
