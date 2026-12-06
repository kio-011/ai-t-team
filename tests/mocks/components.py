"""Управляемые тестовые реализации для ядра и смежных компонентов."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from typing import TypeVar

from agent_core.contracts import ExecutionContext, Message, ToolDefinition
from agent_core.interfaces import (
    AgentEvent,
    Compactor,
    Completion,
    ContextInput,
    EmbeddingResult,
)

_Response = TypeVar("_Response", Completion, EmbeddingResult)


def _take_response(
    responses: deque[_Response | Exception], operation: str,
) -> _Response:
    if not responses:
        raise AssertionError(f"В тесте не задан ответ для {operation}")
    response = responses.popleft()
    if isinstance(response, Exception):
        raise response
    return response


class MockLLMClient:
    """Выдаёт заранее заданные ответы и записывает параметры каждого вызова."""

    def __init__(
        self,
        completions: Sequence[Completion | Exception] = (),
        *,
        embeddings: Sequence[EmbeddingResult | Exception] = (),
        chat_model: str = "mock-chat",
    ) -> None:
        self.chat_model = chat_model
        self._completions = deque(completions)
        self._embeddings = deque(embeddings)
        self.completion_calls: list[
            tuple[tuple[Message, ...], tuple[ToolDefinition, ...], str | None]
        ] = []
        self.embedding_calls: list[tuple[tuple[str, ...], str | None]] = []

    async def complete(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[ToolDefinition] = (),
        traceparent: str | None = None,
    ) -> Completion:
        self.completion_calls.append((tuple(messages), tuple(tools), traceparent))
        return _take_response(self._completions, "complete()")

    async def embed(
        self,
        inputs: Sequence[str],
        *,
        traceparent: str | None = None,
    ) -> EmbeddingResult:
        self.embedding_calls.append((tuple(inputs), traceparent))
        return _take_response(self._embeddings, "embed()")


class MockMemory:
    """Хранит историю в рамках пользователя и диалога."""

    def __init__(
        self,
        memories: Mapping[tuple[str, str | None], Sequence[str]] | None = None,
    ) -> None:
        self._history: dict[tuple[str, str], list[Message]] = {}
        self.append_calls: list[tuple[ExecutionContext, tuple[Message, ...]]] = []
        self._memories = {scope: tuple(items) for scope, items in (memories or {}).items()}

    async def history(self, context: ExecutionContext) -> tuple[Message, ...]:
        return tuple(self._history.get((context.user_id, context.conversation_id), []))

    async def recall(self, query: str, context: ExecutionContext) -> tuple[str, ...]:
        """Вернуть записи, заданные тестом для пользователя и рабочего пространства."""
        return self._memories.get((context.user_id, context.workspace_id), ())

    async def append(self, context: ExecutionContext, messages: Sequence[Message]) -> None:
        key = (context.user_id, context.conversation_id)
        batch = tuple(messages)
        self._history.setdefault(key, []).extend(batch)
        self.append_calls.append((context, batch))


class MockCompactor:
    """Возвращает заданную тестом историю или исходную последовательность."""

    def __init__(self, output: Sequence[Message] | None = None) -> None:
        self._output = tuple(output) if output is not None else None
        self.calls: list[tuple[tuple[Message, ...], str, ExecutionContext]] = []

    async def compact(
        self, history: Sequence[Message], *, model: str, context: ExecutionContext,
    ) -> tuple[Message, ...]:
        batch = tuple(history)
        self.calls.append((batch, model, context))
        return batch if self._output is None else self._output


class MockContextManager:
    def __init__(self, compactor: Compactor) -> None:
        self._compactor = compactor

    async def prepare(self, request: ContextInput, context: ExecutionContext) -> tuple[Message, ...]:
        history = await self._compactor.compact(
            request.history, model=request.model, context=context,
        )
        instructions = tuple(Message("system", text) for text in request.instructions)
        memories = tuple(Message("user", f"Справка из памяти\n{text}") for text in request.memories)
        return (*instructions, *memories, *history, *request.turn)


class MockInstructionLoader:
    def __init__(self, instructions: Mapping[str, Sequence[str]] | None = None) -> None:
        self._instructions = {
            workspace: tuple(texts) for workspace, texts in (instructions or {}).items()
        }
        self.calls: list[ExecutionContext] = []

    async def load(self, context: ExecutionContext) -> tuple[str, ...]:
        self.calls.append(context)
        if context.workspace_id is None:
            return ()
        return self._instructions.get(context.workspace_id, ())


class MockEventSink:
    def __init__(self) -> None:
        self.events: list[AgentEvent] = []

    def emit(self, event: AgentEvent) -> None:
        self.events.append(event)
