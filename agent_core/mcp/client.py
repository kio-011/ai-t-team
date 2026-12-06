"""JSON-RPC клиент для обнаружения и вызова инструментов MCP."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from itertools import count
from typing import TypeVar

from ..contracts import JsonObject
from ..errors import AsyncTimeoutError
from .protocol import MCPError, MCPRPCError, MCPSessionExpired, MCPTransport, invalid_response

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
_Result = TypeVar("_Result")


@dataclass(frozen=True)
class MCPTool:
    name: str
    description: str
    input_schema: JsonObject


class MCPClient:
    def __init__(self, transport: MCPTransport) -> None:
        self._transport = transport
        self._ids = count(1)
        self._lock = asyncio.Lock()
        self._version: str | None = None
        self._has_tools = False

    async def initialize(self) -> str:
        async with self._lock:
            if self._version is None:
                await self._initialize()
            assert self._version is not None
            return self._version

    async def _initialize(self) -> None:
        result = await self._rpc("initialize", {
            "protocolVersion": PROTOCOL_VERSIONS[0],
            "capabilities": {},
            "clientInfo": {"name": "agent-core", "version": "0.1.0"},
        })
        version = result.get("protocolVersion")
        if not isinstance(version, str) or version not in PROTOCOL_VERSIONS:
            raise MCPError("mcp_protocol_version", "Сервер выбрал неподдерживаемую версию MCP.")

        capabilities, server = result.get("capabilities"), result.get("serverInfo")
        if (
            not isinstance(capabilities, dict) or not isinstance(server, dict)
            or not isinstance(server.get("name"), str)
            or not isinstance(server.get("version"), str)
        ):
            raise invalid_response("Сервер MCP вернул некорректные данные инициализации.")
        self._transport.set_protocol_version(version)
        await self._notify("notifications/initialized")
        self._has_tools = isinstance(capabilities.get("tools"), dict)
        self._version = version

    async def _notify(self, method: str, params: JsonObject | None = None) -> None:
        message: JsonObject = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        await self._transport.send(message)

    async def _cancel_request(self, request_id: int) -> None:
        try:
            await asyncio.wait_for(
                self._notify("notifications/cancelled", {"requestId": request_id}),
                timeout=1,
            )
        except MCPSessionExpired:
            self._version = None
        except (MCPError, AsyncTimeoutError):
            pass

    async def _rpc(self, method: str, params: JsonObject) -> JsonObject:
        request_id = next(self._ids)
        try:
            response = await self._transport.send({
                "jsonrpc": "2.0", "id": request_id, "method": method, "params": params,
            })
        except (asyncio.CancelledError, MCPError) as exc:
            if method != "initialize" and (
                isinstance(exc, asyncio.CancelledError) or exc.info.code == "mcp_timeout"
            ):
                await self._cancel_request(request_id)
            raise
        if (
            response is None or response.get("jsonrpc") != "2.0"
            or type(response.get("id")) is not int or response["id"] != request_id
            or ("result" in response) == ("error" in response)
        ):
            raise invalid_response("Ответ MCP не соответствует запросу JSON-RPC.")
        if "error" in response:
            error = response["error"]
            if (
                not isinstance(error, dict) or type(error.get("code")) is not int
                or not isinstance(error.get("message"), str)
            ):
                raise invalid_response("Сервер MCP вернул некорректную ошибку JSON-RPC.")
            raise MCPRPCError(error["code"])

        result = response["result"]
        if not isinstance(result, dict):
            raise invalid_response("Сервер MCP вернул результат вне формата JSON-объекта.")
        return result

    async def _with_session(
        self, operation: Callable[[], Awaitable[_Result]], *, idempotent: bool = False,
    ) -> _Result:
        async with self._lock:
            for attempt in range(2):
                if self._version is None:
                    await self._initialize()
                if not self._has_tools:
                    raise MCPError("mcp_capability", "Сервер MCP не объявил поддержку инструментов.")
                try:
                    return await operation()
                except MCPSessionExpired as exc:
                    self._version = None
                    if attempt:
                        raise
                    if not exc.replay_safe and not idempotent:
                        # После обрыва потока инструмент мог уже выполниться.
                        await self._initialize()
                        raise
        raise AssertionError("MCP session recovery exhausted")

    async def list_tools(self) -> tuple[MCPTool, ...]:
        """Прочитать все страницы каталога инструментов."""
        return await self._with_session(self._list_pages, idempotent=True)

    async def _list_pages(self) -> tuple[MCPTool, ...]:
        tools: dict[str, MCPTool] = {}
        cursors: set[str] = set()
        params: JsonObject = {}
        for _ in range(100):
            result = await self._rpc("tools/list", params)
            page = result.get("tools")
            if not isinstance(page, list):
                raise invalid_response("Сервер MCP вернул некорректный список инструментов.")
            for item in page:
                if not isinstance(item, dict):
                    raise invalid_response("Сервер MCP вернул некорректное описание инструмента.")
                name = item.get("name")
                description = item.get("description", "")
                schema = item.get("inputSchema")
                if (
                    not isinstance(name, str) or not name or name in tools
                    or not isinstance(description, str) or not isinstance(schema, dict)
                ):
                    raise invalid_response("Сервер MCP вернул неверное или повторяющееся описание инструмента.")
                tools[name] = MCPTool(name, description, schema)

            cursor = result.get("nextCursor")
            if cursor is None:
                return tuple(tools.values())
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                raise invalid_response("Некорректный или повторяющийся курсор MCP.")
            cursors.add(cursor)
            params = {"cursor": cursor}
        raise invalid_response("Список инструментов MCP превышает лимит страниц.")

    async def call_tool(self, name: str, arguments: JsonObject) -> JsonObject:
        """Вызвать инструмент по его исходному имени на сервере."""
        async def call() -> JsonObject:
            return await self._rpc("tools/call", {"name": name, "arguments": arguments})

        result = await self._with_session(call)
        if (
            not isinstance(result.get("content", []), list)
            or not isinstance(result.get("structuredContent", {}), dict)
            or not isinstance(result.get("isError", False), bool)
            or not ("content" in result or "structuredContent" in result)
        ):
            raise invalid_response("Сервер MCP вернул некорректный результат инструмента.")
        return result

    async def aclose(self) -> None:
        async with self._lock:
            try:
                await self._transport.aclose()
            finally:
                self._version = None
                self._has_tools = False
