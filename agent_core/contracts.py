"""Контракты worker, ядра и обработчиков инструментов."""

from __future__ import annotations

from asyncio import CancelledError, Event
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal, Protocol, Union

# Рекурсивный алиас вычисляется при импорте и должен работать на Python 3.9.
JsonValue = Union[None, bool, int, float, str, list["JsonValue"], dict[str, "JsonValue"]]  # noqa: UP007
JsonObject = dict[str, JsonValue]
Role = Literal["system", "user", "assistant", "tool"]
Source = Literal["web", "cli"]
AgentStatus = Literal["completed", "failed", "cancelled"]


@dataclass(frozen=True)
class AgentRequest:
    """Данные авторизованной задачи, которые worker может сохранить в очереди."""

    user_id: str
    conversation_id: str
    task_id: str
    message: str
    source: Source
    workspace_id: str | None = None
    traceparent: str | None = None


@dataclass(frozen=True)
class ExecutionContext:
    """Область доступа, трассировка и сигнал отмены одного запуска."""

    user_id: str
    conversation_id: str
    task_id: str
    source: Source
    cancel_event: Event
    workspace_id: str | None = None
    traceparent: str | None = None

    def check_cancelled(self) -> None:
        if self.cancel_event.is_set():
            raise CancelledError


@dataclass(frozen=True)
class ErrorInfo:
    """Стабильный код ошибки и сообщение, пригодное для показа пользователю."""

    code: str
    message: str


@dataclass(frozen=True)
class AgentResult:
    """Итог запуска. При completed задан content, при failed задан error."""

    status: AgentStatus
    content: str | None = None
    error: ErrorInfo | None = None


@dataclass(frozen=True)
class ToolCall:
    """Запрошенный моделью вызов с исходной строкой аргументов."""

    id: str
    name: str
    arguments_json: str


@dataclass(frozen=True)
class Message:
    """Сообщение диалога. У роли tool идентификатор связывает результат с вызовом."""

    role: Role
    content: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None


@dataclass(frozen=True)
class ToolResult:
    """JSON-данные обработчика или структурированная ошибка."""

    data: JsonValue = None
    error: ErrorInfo | None = None


ToolHandler = Callable[[JsonObject, ExecutionContext], Awaitable[ToolResult]]


@dataclass(frozen=True)
class ToolDefinition:
    """Имя инструмента, JSON Schema параметров и асинхронный обработчик."""

    name: str
    description: str
    parameters: JsonObject
    handler: ToolHandler


class Agent(Protocol):
    """Точка входа ядра для worker."""

    async def run(
        self,
        request: AgentRequest,
        *,
        cancel_event: Event | None = None,
    ) -> AgentResult:
        """Обработать одну задачу с поддержкой отмены через cancel_event."""
        ...
