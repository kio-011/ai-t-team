"""Интерфейсы, через которые ядро подключает смежные компоненты."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from .contracts import ExecutionContext, JsonObject, Message, ToolDefinition


@dataclass(frozen=True)
class TokenUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


@dataclass(frozen=True)
class Completion:
    message: Message
    model: str
    usage: TokenUsage | None = None
    finish_reason: str | None = None


@dataclass(frozen=True)
class EmbeddingResult:
    vectors: tuple[tuple[float, ...], ...]
    model: str
    usage: TokenUsage | None = None


class LLMClient(Protocol):
    @property
    def chat_model(self) -> str:
        ...

    async def complete(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[ToolDefinition] = (),
        traceparent: str | None = None,
    ) -> Completion:
        """Передать сообщения, имена инструментов, описания и схемы параметров."""
        ...

    async def embed(
        self,
        inputs: Sequence[str],
        *,
        traceparent: str | None = None,
    ) -> EmbeddingResult:
        """Вернуть векторы в порядке входных текстов."""
        ...


class Memory(Protocol):
    async def history(self, context: ExecutionContext) -> Sequence[Message]:
        """Прочитать историю пользователя и диалога в хронологическом порядке."""
        ...

    async def recall(self, query: str, context: ExecutionContext) -> Sequence[str]:
        """Получить релевантные записи в области доступа задачи."""
        ...

    async def append(self, context: ExecutionContext, messages: Sequence[Message]) -> None:
        """Сохранить группу сообщений целиком в переданном порядке."""
        ...


@dataclass(frozen=True)
class ContextInput:
    history: tuple[Message, ...]
    turn: tuple[Message, ...]
    memories: tuple[str, ...]
    instructions: tuple[str, ...]
    model: str
    tools: tuple[ToolDefinition, ...] = ()


class ContextManager(Protocol):
    async def prepare(
        self, request: ContextInput, context: ExecutionContext,
    ) -> Sequence[Message]:
        """Подготовить сообщения для очередного запроса к модели."""
        ...


class Compactor(Protocol):
    async def compact(
        self, history: Sequence[Message], *, model: str, context: ExecutionContext,
    ) -> Sequence[Message]:
        """Подготовить сокращённую историю с целыми группами вызовов инструментов."""
        ...


class InstructionLoader(Protocol):
    async def load(self, context: ExecutionContext) -> Sequence[str]:
        """Загрузить действующие инструкции рабочего пространства."""
        ...


@dataclass(frozen=True)
class AgentEvent:
    kind: str
    context: ExecutionContext
    details: JsonObject = field(default_factory=dict)


class EventSink(Protocol):
    def emit(self, event: AgentEvent) -> None:
        """Принять событие выполнения задачи."""
        ...
