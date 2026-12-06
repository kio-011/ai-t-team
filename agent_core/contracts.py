"""Контракты worker, ядра и обработчиков инструментов."""

from asyncio import CancelledError, Event
from dataclasses import dataclass
from typing import Awaitable, Callable, Literal, Optional, Protocol, Union


JsonValue = Union[None, bool, int, float, str, list["JsonValue"], dict[str, "JsonValue"]]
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
    workspace_id: Optional[str] = None
    traceparent: Optional[str] = None


@dataclass(frozen=True)
class ExecutionContext:
    """Область доступа, трассировка и сигнал отмены одного запуска."""

    user_id: str
    conversation_id: str
    task_id: str
    source: Source
    cancel_event: Event
    workspace_id: Optional[str] = None
    traceparent: Optional[str] = None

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
    content: Optional[str] = None
    error: Optional[ErrorInfo] = None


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
    content: Optional[str] = None
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: Optional[str] = None


@dataclass(frozen=True)
class ToolResult:
    """JSON-данные обработчика или структурированная ошибка."""

    data: JsonValue = None
    error: Optional[ErrorInfo] = None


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
        cancel_event: Optional[Event] = None,
    ) -> AgentResult:
        """Обработать одну задачу с поддержкой отмены через cancel_event."""
        ...
