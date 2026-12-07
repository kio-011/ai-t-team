"""Контракт транспорта и ошибки MCP."""

from __future__ import annotations

from typing import Protocol

from ..contracts import JsonObject
from ..errors import AgentError


class MCPError(AgentError):
    """Ошибка MCP-соединения или ответа сервера."""


class MCPRPCError(MCPError):
    def __init__(self, rpc_code: int) -> None:
        super().__init__("mcp_rpc_error", f"Сервер MCP вернул ошибку JSON-RPC {rpc_code}.")
        self.rpc_code = rpc_code


class MCPSessionExpired(MCPError):
    def __init__(self, *, replay_safe: bool) -> None:
        super().__init__("mcp_session_expired", "Сессия MCP завершилась.")
        self.replay_safe = replay_safe


class MCPTransport(Protocol):
    async def send(self, message: JsonObject) -> JsonObject | None:
        """Передать JSON-RPC. Для уведомления вернуть None."""
        ...

    def set_protocol_version(self, version: str) -> None:
        ...

    async def aclose(self) -> None:
        ...


def invalid_response(message: str) -> MCPError:
    return MCPError("mcp_invalid_response", message)
