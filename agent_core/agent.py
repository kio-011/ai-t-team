"""Выполнение одной задачи через модель, память и зарегистрированные инструменты."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection
from dataclasses import asdict

from observability.tracing import span

from .contracts import AgentRequest, AgentResult, ErrorInfo, ExecutionContext, JsonValue, Message
from .errors import AgentError
from .interfaces import (
    AgentEvent,
    ContextInput,
    ContextManager,
    EventSink,
    InstructionLoader,
    LLMClient,
    Memory,
)
from .tools import ToolExecutor

logger = logging.getLogger(__name__)


class Agent:
    def __init__(
        self,
        llm: LLMClient,
        executor: ToolExecutor,
        *,
        memory: Memory,
        context_manager: ContextManager,
        instructions: InstructionLoader | None = None,
        events: EventSink | None = None,
        allowed_names: Collection[str] | None = None,
        max_iterations: int = 8,
    ) -> None:
        if type(max_iterations) is not int or max_iterations < 1:
            raise ValueError("Лимит итераций должен быть положительным целым числом.")
        self._llm = llm
        self._executor = executor
        self._memory = memory
        self._context_manager = context_manager
        self._instructions = instructions
        self._events = events
        self._allowed_names = None if allowed_names is None else frozenset(allowed_names)
        self._max_iterations = max_iterations

    async def run(
        self, request: AgentRequest, *, cancel_event: asyncio.Event | None = None,
    ) -> AgentResult:
        """Обработать задачу и вернуть её итоговый статус."""
        signal = cancel_event if cancel_event is not None else asyncio.Event()
        if signal.is_set():
            return AgentResult("cancelled")
        if not all(
            isinstance(value, str) and value.strip()
            for value in (request.message, request.user_id, request.conversation_id, request.task_id)
        ):
            return AgentResult(
                "failed",
                error=ErrorInfo("invalid_request", "Нужны текст запроса и идентификаторы задачи."),
            )

        context = ExecutionContext(
            user_id=request.user_id,
            conversation_id=request.conversation_id,
            task_id=request.task_id,
            source=request.source,
            cancel_event=signal,
            workspace_id=request.workspace_id,
            traceparent=request.traceparent,
        )
        self._emit("started", context)
        work = asyncio.create_task(self._run_loop(request.message, context))
        cancellation = asyncio.create_task(signal.wait())
        try:
            await asyncio.wait((work, cancellation), return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            signal.set()
            raise
        finally:
            for task in (work, cancellation):
                if not task.done():
                    task.cancel()
            await asyncio.gather(work, cancellation, return_exceptions=True)

        if signal.is_set():
            result = AgentResult("cancelled")
        else:
            try:
                result = work.result()
            except AgentError as exc:
                result = AgentResult("failed", error=exc.info)
            except Exception:
                result = AgentResult(
                    "failed", error=ErrorInfo("internal_error", "Не удалось выполнить задачу."),
                )

        self._emit(
            "finished", context, status=result.status,
            error_code=result.error.code if result.error else None,
        )
        return result

    async def _run_loop(self, query: str, context: ExecutionContext) -> AgentResult:
        context.check_cancelled()
        tools = self._executor.definitions(allowed_names=self._allowed_names)
        allowed = frozenset(tool.name for tool in tools)
        history = tuple(await self._memory.history(context))
        context.check_cancelled()
        user_message = Message("user", query)
        await self._memory.append(context, (user_message,))
        context.check_cancelled()
        memories = tuple(await self._memory.recall(query, context))
        turn = [user_message]

        for iteration in range(1, self._max_iterations + 1):
            with span("agent.iteration", {"iteration": iteration}):
                context.check_cancelled()
                instructions = (
                    tuple(await self._instructions.load(context)) if self._instructions is not None else ()
                )
                context.check_cancelled()
                prepared = await self._context_manager.prepare(
                    ContextInput(
                        history=history,
                        turn=tuple(turn),
                        memories=memories,
                        instructions=instructions,
                        model=self._llm.chat_model,
                        tools=tools,
                    ),
                    context,
                )
                context.check_cancelled()
                completion = await self._llm.complete(
                    prepared, tools=tools, traceparent=context.traceparent,
                )
                context.check_cancelled()

                message = completion.message
                if message.role != "assistant" or (message.content is None and not message.tool_calls):
                    raise AgentError("llm_invalid_response", "От модели ожидался ответ ассистента.")
                self._emit(
                    "completion", context, iteration=iteration, model=completion.model,
                    usage=asdict(completion.usage) if completion.usage is not None else None,
                )
                if not message.tool_calls:
                    context.check_cancelled()
                    await self._memory.append(context, (message,))
                    return AgentResult("completed", content=message.content)

                if iteration == self._max_iterations:
                    break
                replies = await self._executor.execute_many(
                    message.tool_calls, context, allowed_names=allowed,
                )
                context.check_cancelled()
                batch = (message, *replies)
                await self._memory.append(context, batch)
                turn.extend(batch)
                self._emit(
                    "tools_completed", context, iteration=iteration,
                    tool_call_ids=[call.id for call in message.tool_calls],
                )

        raise AgentError(
            "iteration_limit",
            f"Достигнут лимит шагов агента ({self._max_iterations}). Задача слишком большая: разбейте её на части.",
        )

    def _emit(self, kind: str, context: ExecutionContext, **details: JsonValue) -> None:
        if self._events is not None:
            try:
                self._events.emit(AgentEvent(kind, context, details))
            except Exception:
                logger.warning("Не удалось передать событие агентного цикла %s.", kind)
