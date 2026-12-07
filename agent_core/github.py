"""Подключение официального GitHub MCP Server для чтения."""

from __future__ import annotations

import os

import httpx

from .contracts import JsonObject
from .mcp import MCPClient, MCPError, StreamableHTTPTransport, register_mcp_tools
from .tools import ToolRegistry

GITHUB_MCP_ENDPOINT = "https://api.githubcopilot.com/mcp/"
GITHUB_READ_TOOLS = (
    "search_repositories",
    "list_issues",
    "issue_read",
    "list_pull_requests",
    "pull_request_read",
)


class GitHubMCPClient(MCPClient):
    async def call_tool(self, name: str, arguments: JsonObject) -> JsonObject:
        if name not in GITHUB_READ_TOOLS:
            raise MCPError("github_tool_not_allowed", "Инструмент GitHub вне списка разрешений.")
        return await super().call_tool(name, arguments)


def github_mcp_client(
    http: httpx.AsyncClient, *, token: str | None = None, timeout: float = 20.0,
) -> GitHubMCPClient:
    token = os.environ.get("GITHUB_MCP_TOKEN", "") if token is None else token
    if not token.strip():
        raise MCPError("github_token_missing", "Задайте GITHUB_MCP_TOKEN для доступа к GitHub MCP.")
    transport = StreamableHTTPTransport(
        http,
        GITHUB_MCP_ENDPOINT,
        bearer_token=token,
        headers={
            "X-MCP-Readonly": "true",
            "X-MCP-Tools": ",".join(GITHUB_READ_TOOLS),
        },
        timeout=timeout,
    )
    return GitHubMCPClient(transport)


async def register_github_tools(
    client: GitHubMCPClient, registry: ToolRegistry,
) -> tuple[str, ...]:
    return await register_mcp_tools(
        client,
        registry,
        prefix="github",
        allowlist=GITHUB_READ_TOOLS,
        required=GITHUB_READ_TOOLS,
    )
