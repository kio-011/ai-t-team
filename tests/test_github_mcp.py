import json
import os
import unittest
from unittest.mock import patch

import httpx

from agent_core.agent import Agent
from agent_core.contracts import AgentRequest, AgentResult, Message, ToolCall
from agent_core.github import github_mcp_client, register_github_tools
from agent_core.interfaces import Completion
from agent_core.mcp import MCPError
from agent_core.tools import ToolExecutor, ToolRegistry
from tests.mocks.components import MockCompactor, MockContextManager, MockLLMClient, MockMemory


_READ_NAMES = {
    "search_repositories", "list_issues", "issue_read", "list_pull_requests", "pull_request_read",
}
_SEARCH = {"query": "github-mcp-server in:name org:github", "perPage": 1}
_ISSUES = {"owner": "github", "repo": "github-mcp-server", "perPage": 1}


async def _check_read_flow(case, client) -> None:
    registry = ToolRegistry()
    registered = await register_github_tools(client, registry)
    expected = {f"github__{name}" for name in _READ_NAMES}
    case.assertEqual(set(registered), expected)
    case.assertEqual({tool.name for tool in registry.definitions()}, expected)

    repositories = await client.call_tool("search_repositories", _SEARCH)
    case.assertFalse(repositories.get("isError", False))
    case.assertTrue(repositories.get("structuredContent") or repositories.get("content"))

    call = ToolCall("github-issues", "github__list_issues", json.dumps(_ISSUES))
    model = MockLLMClient((
        Completion(Message("assistant", tool_calls=(call,)), "mock-chat"),
        Completion(Message("assistant", "Список Issues получен."), "mock-chat"),
    ))
    agent = Agent(
        model, ToolExecutor(registry),
        memory=MockMemory(), context_manager=MockContextManager(MockCompactor()),
    )
    request = AgentRequest("fixture-user", "fixture-dialog", "fixture-task", "Покажи Issues", "cli")
    result = await agent.run(request)

    case.assertEqual(result, AgentResult("completed", content="Список Issues получен."))
    reply = model.completion_calls[1][0][-1]
    case.assertEqual(reply.role, "tool")
    case.assertEqual(reply.tool_call_id, call.id)
    data = json.loads(reply.content)
    case.assertIsNone(data["error"])
    case.assertTrue(data["data"])


def _result(message, result, headers=None):
    return httpx.Response(200, json={
        "jsonrpc": "2.0", "id": message["id"], "result": result,
    }, headers=headers)


def _initialized(message):
    return _result(message, {
        "protocolVersion": "2025-11-25",
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "github-mcp-server", "version": "fixture"},
    }, {"MCP-Session-Id": "fixture-session"})


def _tool(name, **properties):
    return {
        "name": name,
        "description": "Инструмент GitHub",
        "inputSchema": {"type": "object", "properties": properties},
    }


class GitHubMCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_official_endpoint_read_only_and_agent_flow(self):
        calls = []
        methods = []

        def gateway(request):
            self.assertEqual(str(request.url), "https://api.githubcopilot.com/mcp/")
            self.assertEqual(request.headers["Authorization"], "Bearer fixture-token")
            self.assertEqual(request.headers["X-MCP-Readonly"], "true")
            self.assertEqual(set(request.headers["X-MCP-Tools"].split(",")), _READ_NAMES)
            if request.method == "DELETE":
                self.assertEqual(request.headers["MCP-Session-Id"], "fixture-session")
                return httpx.Response(204)

            message = json.loads(request.content)
            method = message["method"]
            methods.append(method)
            if method == "initialize":
                return _initialized(message)
            self.assertEqual(request.headers["MCP-Session-Id"], "fixture-session")
            if method == "notifications/initialized":
                return httpx.Response(202)
            if method == "tools/list":
                if message["params"] == {}:
                    return _result(message, {
                        "tools": [
                            _tool("search_repositories", query={"type": "string"}, perPage={"type": "integer"}),
                            _tool("issue_write"),
                        ],
                        "nextCursor": "issues-and-pulls",
                    })
                self.assertEqual(message["params"], {"cursor": "issues-and-pulls"})
                return _result(message, {
                    "tools": [
                        _tool("list_issues", owner={"type": "string"}, repo={"type": "string"},
                              perPage={"type": "integer"}),
                        _tool("issue_read"), _tool("list_pull_requests"), _tool("pull_request_read"),
                    ],
                })
            self.assertEqual(method, "tools/call")
            calls.append(message["params"])
            if message["params"]["name"] == "search_repositories":
                return _result(message, {"structuredContent": {"items": [{"name": "github-mcp-server"}]}})
            self.assertEqual(message["params"]["name"], "list_issues")
            return _result(message, {"content": [{"type": "text", "text": "Test issue"}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(gateway)) as http:
            client = github_mcp_client(http, token="fixture-token")
            try:
                await _check_read_flow(self, client)
                with self.assertRaises(MCPError) as ctx:
                    await client.call_tool("issue_write", {})
                self.assertEqual(ctx.exception.info.code, "github_tool_not_allowed")
            finally:
                await client.aclose()

        self.assertEqual(methods, [
            "initialize", "notifications/initialized", "tools/list", "tools/list", "tools/call", "tools/call",
        ])
        self.assertEqual(calls, [
            {"name": "search_repositories", "arguments": _SEARCH},
            {"name": "list_issues", "arguments": _ISSUES},
        ])

    async def test_missing_read_tool_prevents_partial_registration(self):
        def gateway(request):
            message = json.loads(request.content)
            if message["method"] == "initialize":
                return _initialized(message)
            if message["method"] == "notifications/initialized":
                return httpx.Response(202)
            return _result(message, {"tools": [_tool("search_repositories")]})

        registry = ToolRegistry()
        async with httpx.AsyncClient(transport=httpx.MockTransport(gateway)) as http:
            client = github_mcp_client(http, token="fixture-token")
            with self.assertRaises(MCPError) as ctx:
                await register_github_tools(client, registry)
        self.assertEqual(ctx.exception.info.code, "mcp_missing_tools")
        self.assertEqual(registry.definitions(), ())

    async def test_requires_token_from_explicit_input_or_environment(self):
        def gateway(request):
            self.fail("Проверка токена должна завершиться до HTTP-запроса")

        async with httpx.AsyncClient(transport=httpx.MockTransport(gateway)) as http:
            with patch.dict(os.environ, {"GITHUB_MCP_TOKEN": ""}):
                with self.assertRaises(MCPError) as ctx:
                    github_mcp_client(http)
            self.assertEqual(ctx.exception.info.code, "github_token_missing")


@unittest.skipUnless(os.environ.get("RUN_GITHUB_MCP_SMOKE") == "1", "Живая проверка запускается отдельно")
class GitHubMCPLiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_flow_on_public_repository(self):
        async with httpx.AsyncClient() as http:
            client = github_mcp_client(http)
            try:
                await _check_read_flow(self, client)
            finally:
                await client.aclose()
