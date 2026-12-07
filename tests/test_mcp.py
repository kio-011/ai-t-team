import asyncio
import json
import unittest

import httpx

from agent_core.contracts import ExecutionContext, ToolCall
from agent_core.mcp import (
    MCPClient,
    MCPError,
    MCPRPCError,
    MCPSessionExpired,
    StreamableHTTPTransport,
    register_mcp_tools,
)
from agent_core.tools import ToolExecutor, ToolRegistry

_VERSION = "2025-11-25"


def _result(message, result, headers=None):
    return httpx.Response(200, json={
        "jsonrpc": "2.0", "id": message["id"], "result": result,
    }, headers=headers)


def _initialized(message, *, session=None, version=_VERSION):
    headers = {"MCP-Session-Id": session} if session else None
    return _result(message, {
        "protocolVersion": version,
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "fixture-server", "version": "0.1.0"},
    }, headers)


def _tool(name, schema=None):
    return {
        "name": name,
        "description": "Тестовый инструмент",
        "inputSchema": schema if schema is not None else {"type": "object"},
    }


def _sse(content):
    return httpx.Response(
        200, content=content.encode("utf-8"), headers={"Content-Type": "text/event-stream"},
    )


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, content):
        self.content = content

    async def __aiter__(self):
        for offset in range(0, len(self.content), 17):
            yield self.content[offset:offset + 17]


class MCPTests(unittest.IsolatedAsyncioTestCase):
    def client(self, gateway, **options):
        http = httpx.AsyncClient(
            transport=httpx.MockTransport(gateway), follow_redirects=True,
            auth=("fixture-user", "fixture-password"),
        )
        self.addAsyncCleanup(http.aclose)
        return MCPClient(StreamableHTTPTransport(http, "https://mcp.test/tools", **options))

    async def test_initializes_paginates_calls_and_closes_session(self):
        requests = []
        version = "2025-06-18"

        def gateway(request):
            self.assertEqual(str(request.url), "https://mcp.test/tools")
            self.assertEqual(request.headers["Authorization"], "Bearer fixture-token")
            self.assertEqual(request.headers["X-Toolset"], "notes")
            if request.method == "DELETE":
                requests.append(("delete", None))
                self.assertEqual(request.headers["MCP-Session-Id"], "session-a")
                self.assertEqual(request.headers["MCP-Protocol-Version"], version)
                return httpx.Response(405)

            self.assertEqual(request.headers["Accept"], "application/json, text/event-stream")
            self.assertEqual(request.headers["Content-Type"], "application/json")
            message = json.loads(request.content)
            method = message["method"]
            requests.append((method, message.get("id")))
            if method == "initialize":
                self.assertNotIn("MCP-Session-Id", request.headers)
                self.assertNotIn("MCP-Protocol-Version", request.headers)
                self.assertEqual(message["params"]["protocolVersion"], _VERSION)
                self.assertEqual(message["params"]["capabilities"], {})
                return _initialized(message, session="session-a", version=version)

            self.assertEqual(request.headers["MCP-Session-Id"], "session-a")
            self.assertEqual(request.headers["MCP-Protocol-Version"], version)
            if method == "notifications/initialized":
                self.assertNotIn("id", message)
                return httpx.Response(202)
            if method == "tools/list":
                if message["params"] == {}:
                    return _result(message, {"tools": [_tool("list_notes")], "nextCursor": "page-2"})
                self.assertEqual(message["params"], {"cursor": "page-2"})
                return _result(message, {"tools": [_tool("read_note")]})
            self.assertEqual(method, "tools/call")
            self.assertEqual(message["params"], {"name": "read_note", "arguments": {"id": "n1"}})
            return _result(message, {"structuredContent": {"note": "n1"}})

        client = self.client(gateway, bearer_token="fixture-token", headers={"X-Toolset": "notes"})
        self.assertEqual(await client.initialize(), version)
        tools = await client.list_tools()
        self.assertEqual([tool.name for tool in tools], ["list_notes", "read_note"])
        self.assertEqual(await client.call_tool("read_note", {"id": "n1"}), {
            "structuredContent": {"note": "n1"},
        })
        await client.aclose()
        self.assertEqual(requests, [
            ("initialize", 1), ("notifications/initialized", None), ("tools/list", 2),
            ("tools/list", 3), ("tools/call", 4), ("delete", None),
        ])

    async def test_reads_sse_chunks_and_replies_to_server_ping(self):
        ping_replies = []

        def gateway(request):
            message = json.loads(request.content)
            method = message.get("method")
            if method == "initialize":
                return _initialized(message, session="sse-session")
            if method == "notifications/initialized":
                return httpx.Response(202)
            if method is None:
                self.assertEqual(request.headers["MCP-Session-Id"], "sse-session")
                ping_replies.append(message)
                return httpx.Response(202)

            self.assertEqual(method, "tools/list")
            result = json.dumps({"tools": [_tool("list_notes")]})
            text = (
                ": heartbeat\r\n\r\n"
                'data: {"jsonrpc":"2.0",\r\n'
                'data: "method":"notifications/message"}\r\n\r\n'
                'data: {"jsonrpc":"2.0","id":"server-ping","method":"ping"}\r\n\r\n'
                'data: {"jsonrpc":"2.0","id":999,"result":{}}\r\n\r\n'
                "event: message\r\n"
                f'data: {{"jsonrpc":"2.0","id":{message["id"]},"result":{result}}}\r\n\r\n'
            )
            return httpx.Response(
                200, stream=_Chunks(text.encode("utf-8")),
                headers={"Content-Type": "text/event-stream; charset=utf-8"},
            )

        tools = await self.client(gateway).list_tools()
        self.assertEqual([tool.name for tool in tools], ["list_notes"])
        self.assertEqual(ping_replies, [{"jsonrpc": "2.0", "id": "server-ping", "result": {}}])

    async def test_resumes_stream_without_reposting_rpc(self):
        request_ids = []

        def gateway(request):
            if request.method == "GET":
                self.assertEqual(request.headers["Accept"], "text/event-stream")
                self.assertEqual(request.headers["Last-Event-ID"], "cursor-1")
                self.assertEqual(request.headers["MCP-Session-Id"], "resume-session")
                result = {"jsonrpc": "2.0", "id": request_ids[0], "result": {"content": []}}
                return _sse(f"data: {json.dumps(result)}\n\n")
            message = json.loads(request.content)
            if message["method"] == "initialize":
                return _initialized(message, session="resume-session")
            if message["method"] == "notifications/initialized":
                return httpx.Response(202)
            self.assertEqual(message["method"], "tools/call")
            request_ids.append(message["id"])
            return _sse("retry: 0\nid: cursor-1\ndata:\n\n")

        self.assertEqual(await self.client(gateway).call_tool("read", {}), {"content": []})
        self.assertEqual(len(request_ids), 1)

    async def test_expired_session_restarts_pagination_with_new_cursor(self):
        sessions = []
        pages = []

        def gateway(request):
            message = json.loads(request.content)
            method = message["method"]
            if method == "initialize":
                self.assertNotIn("MCP-Session-Id", request.headers)
                session = f"session-{len(sessions) + 1}"
                sessions.append(session)
                return _initialized(message, session=session)
            if method == "notifications/initialized":
                return httpx.Response(202)
            cursor = message["params"].get("cursor")
            pages.append((request.headers["MCP-Session-Id"], cursor))
            if len(sessions) == 1 and cursor:
                return httpx.Response(404)
            if len(sessions) == 1:
                return _result(message, {"tools": [_tool("expired")], "nextCursor": "old-cursor"})
            return _result(message, {"tools": [_tool("fresh")]})

        result = await self.client(gateway).list_tools()
        self.assertEqual([tool.name for tool in result], ["fresh"])
        self.assertEqual(pages, [
            ("session-1", None), ("session-1", "old-cursor"), ("session-2", None),
        ])

    async def test_expired_session_before_dispatch_replays_call_once(self):
        sessions = []
        calls = []

        def gateway(request):
            message = json.loads(request.content)
            if message["method"] == "initialize":
                session = f"session-{len(sessions) + 1}"
                sessions.append(session)
                self.assertNotIn("MCP-Session-Id", request.headers)
                return _initialized(message, session=session)
            if message["method"] == "notifications/initialized":
                return httpx.Response(202)
            calls.append((request.headers["MCP-Session-Id"], message["params"]))
            if len(calls) == 1:
                return httpx.Response(404)
            return _result(message, {"structuredContent": {"ok": True}})

        result = await self.client(gateway).call_tool("read", {"id": 1})
        self.assertEqual(result["structuredContent"], {"ok": True})
        self.assertEqual(calls, [
            ("session-1", {"name": "read", "arguments": {"id": 1}}),
            ("session-2", {"name": "read", "arguments": {"id": 1}}),
        ])

    async def test_expired_resumption_starts_new_session_without_replaying_tool(self):
        sessions = []
        calls = []

        def gateway(request):
            if request.method == "GET":
                self.assertEqual(request.headers["Last-Event-ID"], "cursor")
                return httpx.Response(404)
            message = json.loads(request.content)
            method = message["method"]
            if method == "initialize":
                session = f"s{len(sessions) + 1}"
                sessions.append(session)
                self.assertNotIn("MCP-Session-Id", request.headers)
                return _initialized(message, session=session)
            if method == "notifications/initialized":
                return httpx.Response(202)
            calls.append(method)
            return _sse("retry: 0\nid: cursor\ndata:\n\n")

        client = self.client(gateway)
        with self.assertRaises(MCPSessionExpired) as ctx:
            await client.call_tool("update", {})
        self.assertFalse(ctx.exception.replay_safe)
        self.assertEqual(calls, ["tools/call"])
        self.assertEqual(sessions, ["s1", "s2"])

    async def test_refuses_wrong_response_id_and_rpc_errors_are_typed(self):
        def gateway(request):
            message = json.loads(request.content)
            if message["method"] == "initialize":
                return _initialized(message)
            if message["method"] == "notifications/initialized":
                return httpx.Response(202)
            if message["method"] == "tools/list":
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": 999, "result": {"tools": []}})
            return httpx.Response(200, json={
                "jsonrpc": "2.0", "id": message["id"],
                "error": {"code": -32602, "message": "private provider detail"},
            })

        client = self.client(gateway)
        with self.assertRaises(MCPError) as ctx:
            await client.list_tools()
        self.assertEqual(ctx.exception.info.code, "mcp_invalid_response")
        with self.assertRaises(MCPRPCError) as ctx:
            await client.call_tool("read", {})
        self.assertEqual(ctx.exception.rpc_code, -32602)
        self.assertNotIn("private provider detail", str(ctx.exception))

    async def test_rejects_repeated_cursor(self):
        def gateway(request):
            message = json.loads(request.content)
            if message["method"] == "initialize":
                return _initialized(message)
            if message["method"] == "notifications/initialized":
                return httpx.Response(202)
            return _result(message, {"tools": [], "nextCursor": "repeat"})

        with self.assertRaises(MCPError) as ctx:
            await self.client(gateway).list_tools()
        self.assertEqual(ctx.exception.info.code, "mcp_invalid_response")

    async def test_maps_auth_errors_and_stays_on_configured_endpoint(self):
        for status, expected_code in ((401, "mcp_auth"), (307, "mcp_http_error")):
            with self.subTest(status=status):
                hosts = []

                def gateway(request, *, hosts=hosts, status=status):
                    hosts.append(request.url.host)
                    return httpx.Response(status, headers={"Location": "https://other.test/mcp"})

                with self.assertRaises(MCPError) as ctx:
                    await self.client(gateway, bearer_token="fixture").initialize()
                self.assertEqual(ctx.exception.info.code, expected_code)
                self.assertEqual(hosts, ["mcp.test"])

    async def test_rejects_unsupported_protocol_version(self):
        methods = []

        def gateway(request):
            message = json.loads(request.content)
            methods.append(message["method"])
            return _initialized(message, version="unsupported")

        with self.assertRaises(MCPError) as ctx:
            await self.client(gateway).initialize()
        self.assertEqual(ctx.exception.info.code, "mcp_protocol_version")
        self.assertEqual(methods, ["initialize"])

    async def test_cancellation_notifies_server_with_original_rpc_id(self):
        pending = asyncio.Event()
        request_ids = []
        cancelled_ids = []

        async def gateway(request):
            message = json.loads(request.content)
            method = message["method"]
            if method == "initialize":
                return _initialized(message, session="cancel-session")
            if method == "notifications/initialized":
                return httpx.Response(202)
            if method == "notifications/cancelled":
                self.assertNotIn("id", message)
                self.assertEqual(request.headers["MCP-Session-Id"], "cancel-session")
                cancelled_ids.append(message["params"]["requestId"])
                return httpx.Response(202)
            self.assertEqual(method, "tools/call")
            request_ids.append(message["id"])
            pending.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(self.client(gateway).call_tool("read", {}))
        await asyncio.wait_for(pending.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(cancelled_ids, request_ids)

    async def test_registers_allowed_tools_and_preserves_call_ids_through_executor(self):
        remote_calls = []

        def gateway(request):
            message = json.loads(request.content)
            method = message["method"]
            if method == "initialize":
                return _initialized(message)
            if method == "notifications/initialized":
                return httpx.Response(202)
            if method == "tools/list":
                return _result(message, {"tools": [
                    _tool("read", {
                        "type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"],
                    }),
                    _tool("write"),
                ]})
            remote_calls.append(message["params"])
            if message["params"]["arguments"]["id"] == 2:
                return _result(message, {
                    "content": [{"type": "text", "text": "Missing record"}], "isError": True,
                })
            return _result(message, {"structuredContent": {"result": "ok"}})

        registry = ToolRegistry()
        names = await register_mcp_tools(
            self.client(gateway), registry, prefix="notes", allowlist={"read"},
        )
        self.assertEqual(names, ("notes__read",))
        self.assertIsNone(registry.get("notes__write"))
        context = ExecutionContext("user", "dialog", "task", "cli", asyncio.Event())
        messages = await ToolExecutor(registry).execute_many((
            ToolCall("bad", "notes__read", "{}"),
            ToolCall("first", "notes__read", '{"id":1}'),
            ToolCall("error", "notes__read", '{"id":2}'),
        ), context)
        self.assertEqual([message.tool_call_id for message in messages], ["bad", "first", "error"])
        self.assertEqual(remote_calls, [
            {"name": "read", "arguments": {"id": 1}},
            {"name": "read", "arguments": {"id": 2}},
        ])
        self.assertEqual(json.loads(messages[0].content)["error"]["code"], "invalid_arguments")
        self.assertEqual(json.loads(messages[1].content)["data"], {"result": "ok"})
        self.assertEqual(json.loads(messages[2].content)["error"]["code"], "mcp_tool_error")

    async def test_aliases_keep_server_prefix_for_dotted_and_long_names(self):
        names = ("admin.list", "admin_list", "a" * 100)

        def gateway(request):
            message = json.loads(request.content)
            if message["method"] == "initialize":
                return _initialized(message)
            if message["method"] == "notifications/initialized":
                return httpx.Response(202)
            return _result(message, {"tools": [_tool(name) for name in names]})

        registry = ToolRegistry()
        aliases = await register_mcp_tools(
            self.client(gateway), registry, prefix="server", allowlist=names,
        )
        self.assertEqual(len(set(aliases)), len(names))
        self.assertEqual(aliases[1], "server__admin_list")
        for alias in aliases:
            self.assertTrue(alias.startswith("server__"))
            self.assertRegex(alias, r"^[A-Za-z0-9_-]{1,64}$")

    async def test_rejects_non_json_constants_and_oversized_messages(self):
        for body in (b'{"jsonrpc":"2.0","id":1,"result":NaN}', b"x" * 65):
            with self.subTest(body=body):
                def gateway(request, *, body=body):
                    return httpx.Response(
                        200, content=body, headers={"Content-Type": "application/json"},
                    )

                with self.assertRaises(MCPError) as ctx:
                    await self.client(gateway, max_message_bytes=64).initialize()
                self.assertEqual(ctx.exception.info.code, "mcp_invalid_response")

    async def test_timeout_notifies_server_without_reissuing_tool_call(self):
        calls = []
        cancellations = []

        async def gateway(request):
            message = json.loads(request.content)
            method = message["method"]
            if method == "initialize":
                return _initialized(message)
            if method == "notifications/initialized":
                return httpx.Response(202)
            if method == "notifications/cancelled":
                cancellations.append(message["params"]["requestId"])
                return httpx.Response(202)
            calls.append(message["id"])
            await asyncio.Event().wait()

        with self.assertRaises(MCPError) as ctx:
            await self.client(gateway, timeout=0.05).call_tool("read", {})
        self.assertEqual(ctx.exception.info.code, "mcp_timeout")
        self.assertEqual(len(calls), 1)
        self.assertEqual(cancellations, calls)

    async def test_registration_is_atomic_if_any_allowed_schema_is_invalid(self):
        def gateway(request):
            message = json.loads(request.content)
            if message["method"] == "initialize":
                return _initialized(message)
            if message["method"] == "notifications/initialized":
                return httpx.Response(202)
            return _result(message, {"tools": [_tool("read"), _tool("other", {"type": "string"})]})

        registry = ToolRegistry()
        with self.assertRaises(ValueError):
            await register_mcp_tools(
                self.client(gateway), registry, prefix="server", allowlist={"read", "other"},
            )
        self.assertEqual(registry.definitions(), ())
