"""Регистрация инструментов MCP в общем реестре."""

import hashlib
import re
from collections.abc import Collection

from ..contracts import (
    ErrorInfo,
    ExecutionContext,
    JsonObject,
    ToolDefinition,
    ToolHandler,
    ToolResult,
)
from ..tools import ToolRegistry
from .client import MCPClient
from .protocol import MCPError


def _alias(prefix: str, name: str) -> str:
    alias = f"{prefix}__{name}"
    if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", alias):
        return alias
    sanitized = re.sub(r"[^A-Za-z0-9_-]", "_", alias)
    suffix = hashlib.sha256(alias.encode("utf-8")).hexdigest()[:10]
    return f"{sanitized[:53]}_{suffix}"


def _handler(client: MCPClient, name: str) -> ToolHandler:
    async def invoke(arguments: JsonObject, context: ExecutionContext) -> ToolResult:
        context.check_cancelled()
        try:
            result = await client.call_tool(name, arguments)
        except MCPError as exc:
            return ToolResult(error=exc.info)

        data = result.get("structuredContent", result.get("content"))
        error = None
        if result.get("isError"):
            error = ErrorInfo("mcp_tool_error", "Инструмент MCP сообщил об ошибке выполнения.")
        return ToolResult(data=data, error=error)

    return invoke


async def register_mcp_tools(
    client: MCPClient,
    registry: ToolRegistry,
    *,
    prefix: str,
    allowlist: Collection[str],
    required: Collection[str] = (),
) -> tuple[str, ...]:
    """Зарегистрировать разрешённые удалённые имена с префиксом сервера."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,51}", prefix):
        raise ValueError("Укажите префикс MCP длиной до 51 символа из латинских букв, цифр, '-' и '_'.")
    allowed = frozenset(allowlist)
    required_names = frozenset(required)
    if not required_names <= allowed:
        raise ValueError("Обязательные инструменты MCP должны быть в списке разрешений.")
    if not allowed:
        return ()

    selected = [tool for tool in await client.list_tools() if tool.name in allowed]
    missing = required_names - {tool.name for tool in selected}
    if missing:
        formatted = ", ".join(sorted(missing))
        raise MCPError("mcp_missing_tools", f"Сервер MCP не предоставил инструменты {formatted}.")

    definitions = tuple(
        ToolDefinition(_alias(prefix, tool.name), tool.description, tool.input_schema, _handler(client, tool.name))
        for tool in selected
    )
    registry.register_many(definitions)
    return tuple(tool.name for tool in definitions)
