import asyncio
import json
import unittest

from agent_core.contracts import ExecutionContext, ToolCall, ToolDefinition, ToolResult
from agent_core.tools import ToolExecutor, ToolRegistry
from tests.mocks.tools import MockToolHandler


def _definition(name, handler):
    return ToolDefinition(name, "Проверочный инструмент.", {"type": "object"}, handler)


class ToolRegistryTests(unittest.TestCase):
    def test_registration_protects_schema_and_lists_available_tools(self):
        registry = ToolRegistry()
        handler = MockToolHandler(ToolResult())
        schema = {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        }
        registry.register(ToolDefinition("files__read", "Прочитать файл.", schema, handler))
        registry.register(_definition("calendar__list", handler))

        schema["required"].clear()
        visible = registry.get("files__read")
        self.assertIs(visible.handler, handler)
        self.assertEqual(visible.parameters["required"], ["path"])
        visible.parameters["required"].clear()
        self.assertEqual(registry.get("files__read").parameters["required"], ["path"])
        self.assertEqual([tool.name for tool in registry.definitions(
            allowed_names={"files__read"},
        )], ["files__read"])
        self.assertIsNone(registry.get("unknown"))

    def test_duplicate_invalid_names_and_invalid_schemas_are_rejected(self):
        registry = ToolRegistry()
        handler = MockToolHandler(ToolResult())
        registry.register(_definition("valid", handler))
        invalid = (
            _definition("valid", handler),
            _definition("bad.name", handler),
            _definition("x" * 65, handler),
            ToolDefinition("malformed", "", {"type": "object", "required": "path"}, handler),
            ToolDefinition("unknown_draft", "", {"$schema": "https://schema.test/draft"}, handler),
            ToolDefinition("invalid_draft", "", {"$schema": []}, handler),
        )
        for definition in invalid:
            with self.subTest(name=definition.name), self.assertRaises(ValueError):
                registry.register(definition)
        self.assertEqual([tool.name for tool in registry.definitions()], ["valid"])


class ToolExecutorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.context = ExecutionContext("user", "dialog", "task", "cli", asyncio.Event())
        self.registry = ToolRegistry()
        self.executor = ToolExecutor(self.registry)

    def register(self, name, handler):
        self.registry.register(_definition(name, handler))

    async def test_unavailable_and_unknown_tools_return_errors_with_their_ids(self):
        handler = MockToolHandler(ToolResult())
        self.register("read", handler)
        calls = (ToolCall("blocked", "read", "{}"), ToolCall("missing", "unknown", "{}"))
        replies = await self.executor.execute_many(calls, self.context, allowed_names=set())

        self.assertEqual([message.role for message in replies], ["tool", "tool"])
        self.assertEqual([message.tool_call_id for message in replies], ["blocked", "missing"])
        self.assertEqual(
            [json.loads(message.content)["error"]["code"] for message in replies],
            ["tool_not_allowed", "unknown_tool"],
        )
        self.assertEqual(handler.calls, [])

    async def test_validates_json_object_and_nested_schema_before_handler(self):
        handler = MockToolHandler(ToolResult(data={"ok": True}))
        self.registry.register(ToolDefinition("read", "", {
            "type": "object",
            "properties": {"path": {"$ref": "#/$defs/path"}},
            "required": ["path"],
            "additionalProperties": False,
            "$defs": {"path": {"type": "string", "minLength": 1}},
        }, handler))
        arguments = (
            "[1]", "{", "{}", '{"path":4}', '{"path":""}', '{"path":"x","extra":true}',
            '{"path":"a","path":"b"}', '{"path":NaN}', '{"path":1e999}',
        )
        for raw in arguments:
            with self.subTest(arguments=raw):
                reply = await self.executor.execute(ToolCall("invalid", "read", raw), self.context)
                self.assertEqual(json.loads(reply.content)["error"]["code"], "invalid_arguments")
        self.assertEqual(handler.calls, [])

        reply = await self.executor.execute(ToolCall("valid", "read", '{"path":"notes.txt"}'), self.context)
        self.assertEqual(reply.tool_call_id, "valid")
        self.assertEqual(json.loads(reply.content), {"data": {"ok": True}, "error": None})
        self.assertEqual(handler.calls, [({"path": "notes.txt"}, self.context)])

    async def test_limits_argument_size_and_reports_unresolved_schema(self):
        handler = MockToolHandler(ToolResult())
        self.register("read", handler)
        executor = ToolExecutor(self.registry, max_argument_bytes=8)
        reply = await executor.execute(ToolCall("large", "read", '{"x":"текст"}'), self.context)
        self.assertEqual(json.loads(reply.content)["error"]["code"], "invalid_arguments")

        self.registry.register(ToolDefinition("external", "", {
            "type": "object",
            "$ref": "https://schema.test/missing",
        }, handler))
        reply = await self.executor.execute(ToolCall("schema", "external", "{}"), self.context)
        self.assertEqual(json.loads(reply.content)["error"]["code"], "invalid_tool_schema")
        self.assertEqual(handler.calls, [])

    async def test_multiple_calls_run_in_order_and_continue_after_an_error(self):
        phases = []

        async def handler(arguments, context):
            value = arguments["value"]
            phases.append(("start", value))
            await asyncio.sleep(0)
            phases.append(("finish", value))
            return ToolResult(data=value)

        self.register("read", handler)
        calls = (
            ToolCall("first", "read", '{"value":1}'),
            ToolCall("invalid", "read", "{"),
            ToolCall("last", "read", '{"value":2}'),
        )
        replies = await self.executor.execute_many(calls, self.context, allowed_names={"read"})
        payloads = [json.loads(reply.content) for reply in replies]

        self.assertEqual(phases, [("start", 1), ("finish", 1), ("start", 2), ("finish", 2)])
        self.assertEqual([reply.tool_call_id for reply in replies], ["first", "invalid", "last"])
        self.assertEqual([payload["data"] for payload in payloads], [1, None, 2])
        self.assertEqual(payloads[1]["error"]["code"], "invalid_arguments")

    async def test_timeout_cancels_handler_and_allows_next_call(self):
        stopped = asyncio.Event()
        fast = MockToolHandler(ToolResult(data="готово"))

        async def slow(arguments, context):
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        self.register("slow", slow)
        self.register("fast", fast)
        executor = ToolExecutor(self.registry, timeout=0.01)
        first, second = await executor.execute_many(
            (ToolCall("a", "slow", "{}"), ToolCall("b", "fast", "{}")), self.context,
        )
        self.assertTrue(stopped.is_set())
        self.assertEqual(json.loads(first.content)["error"]["code"], "tool_timeout")
        self.assertEqual(json.loads(second.content)["data"], "готово")

    async def test_result_size_and_invalid_results_are_reported_with_original_ids(self):
        executor = ToolExecutor(self.registry, max_result_bytes=256)
        self.register("large", MockToolHandler(ToolResult(data="я" * 180)))
        self.register("invalid", MockToolHandler(ToolResult(data=float("inf"))))

        async def broken(arguments, context):
            raise RuntimeError("private upstream information")

        self.register("broken", broken)
        replies = await executor.execute_many(
            tuple(ToolCall(name, name, "{}") for name in ("large", "invalid", "broken")),
            self.context,
        )
        self.assertEqual([reply.tool_call_id for reply in replies], ["large", "invalid", "broken"])
        self.assertEqual(
            [json.loads(reply.content)["error"]["code"] for reply in replies],
            ["tool_result_limit", "invalid_tool_result", "tool_error"],
        )
        for reply in replies:
            self.assertLessEqual(len(reply.content.encode("utf-8")), 256)
            self.assertNotIn("private upstream information", reply.content)

    async def test_cancel_stops_active_tool_and_prevents_later_calls(self):
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def waiting(arguments, context):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        later = MockToolHandler(ToolResult())
        self.register("waiting", waiting)
        self.register("later", later)
        task = asyncio.create_task(self.executor.execute_many(
            (ToolCall("a", "waiting", "{}"), ToolCall("b", "later", "{}")), self.context,
        ))
        await asyncio.wait_for(started.wait(), 1)
        self.context.cancel_event.set()

        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        self.assertTrue(stopped.is_set())
        self.assertEqual(later.calls, [])
