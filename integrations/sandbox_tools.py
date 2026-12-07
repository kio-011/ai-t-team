"""Склейка инструментов участника 2 с ядром (участник 1) и песочницей (участник 3).

Что делает модуль:

* `register_sandbox_tools` превращает каталог `nemo_tools.catalog` в `ToolDefinition`
  и кладёт их в реестр ядра. Обработчик не запускает ничего сам: он зовёт
  `RuntimeService.execute_tool` (или `run_shell`) участника 3, а тот проверяет
  квоту, запускает runner в контейнере пользователя и синхронизирует
  `workspace_files`.
* `SandboxInstructionLoader` реализует `InstructionLoader` ядра. Ядро вызывает
  загрузчик на каждой итерации цикла, а инструкции лежат в контейнере, поэтому
  результат кэшируется на задачу: в песочницу за ними идём один раз.

`user_id`, `task_id` и прочий контекст берутся только из `ExecutionContext`, но не из
аргументов модели.
"""

from __future__ import annotations

import logging
from asyncio import CancelledError
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

from agent_core.contracts import (
    ErrorInfo,
    ExecutionContext,
    JsonObject,
    ToolDefinition,
    ToolResult,
)
from nemo_tools.catalog import SHELL_TOOL, tool_specs
from nemo_tools.limits import json_size
from runtime.errors import RuntimeFailure

log = logging.getLogger("nemo.sandbox_tools")

# Ядро заменяет результат больше 32 КБ ошибкой, а не обрезает, поэтому вывод команды
# режется здесь: stderr до 8 КБ, всё вместе до 28 КБ (JSON-байты).
SHELL_TOTAL_BUDGET = 28 * 1024
SHELL_STDERR_BUDGET = 8 * 1024
_SHELL_FIELDS_OVERHEAD = 256
_CUT_MARK = "\n...[пропущена середина вывода]...\n"
_NOTE_FILES = ("AGENTS.md", "SKILL.md")


# --------------------------------------------------------------------- обрезка вывода


def _largest(text: str, budget: int, take: Callable[[str, int], str]) -> str:
    """Самый длинный кусок text (начало или конец), JSON-размер которого не больше budget."""
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if json_size(take(text, middle)) <= budget:
            low = middle
        else:
            high = middle - 1
    return take(text, low)


def clip_middle(text: str, budget: int) -> tuple[str, bool]:
    """Оставляет начало и конец текста, чтобы его JSON-размер не превышал `budget`.

    Конец вывода команды часто важнее начала (там итог и ошибка), поэтому режется
    середина.
    """
    if json_size(text) <= budget:
        return text, False
    room = max(budget - json_size(_CUT_MARK), 0)
    head = _largest(text, room * 3 // 5, lambda value, size: value[:size])
    tail = _largest(text, room - json_size(head), lambda value, size: value[len(value) - size :])
    return head + _CUT_MARK + tail, True


def _shell_data(result: Any) -> JsonObject:
    stderr, stderr_cut = clip_middle(result.stderr or "", SHELL_STDERR_BUDGET)
    stdout_budget = max(
        SHELL_TOTAL_BUDGET - _SHELL_FIELDS_OVERHEAD - json_size(stderr), 1024
    )
    stdout, stdout_cut = clip_middle(result.stdout or "", stdout_budget)
    data: JsonObject = {
        "exit_code": result.exit_code,
        "stdout": stdout,
        "stderr": stderr,
    }
    if result.timed_out:
        data["timed_out"] = True
    if result.truncated or stdout_cut or stderr_cut:
        data["truncated"] = True
    return data


# ------------------------------------------------------------------ результат инструмента


def _tool_data(result: Any) -> JsonObject:
    data: JsonObject = {"content": result.content}
    if result.truncated:
        data["truncated"] = True
    if result.extra_instructions:
        data["extra_instructions"] = result.extra_instructions
    if result.metadata:
        data["metadata"] = dict(result.metadata)
    return data


def _failure(code: str, message: str) -> ToolResult:
    return ToolResult(error=ErrorInfo(code, message))


def _touches_instructions(result: Any) -> bool:
    paths = (result.metadata or {}).get("changed_paths") or []
    return any(
        isinstance(path, str) and path.rsplit("/", 1)[-1] in _NOTE_FILES for path in paths
    )


# -------------------------------------------------------------------- загрузчик инструкций


class SandboxInstructionLoader:
    """`InstructionLoader` ядра поверх `RuntimeService.execute_tool`.

    Первый вызов в задаче идёт в песочницу, остальные берутся из кэша. Кэш сбрасывается
    при завершении задачи (`forget`), после сжатия контекста (`on_compacted`) и когда
    агент сам правит `AGENTS.md` или навык (`invalidate_cache`).
    """

    def __init__(self, runtime: Any, *, max_cached_tasks: int = 256) -> None:
        self._runtime = runtime
        self._cache: OrderedDict[str, tuple[str, ...]] = OrderedDict()
        self._max = max_cached_tasks
        self.enabled = True

    async def load(self, context: ExecutionContext) -> tuple[str, ...]:
        if not self.enabled:
            return ()
        cached = self._cache.get(context.task_id)
        if cached is not None:
            self._cache.move_to_end(context.task_id)
            return cached

        parts: list[str] = []
        try:
            instructions = await self._call(context, "get_instructions")
            skills = await self._call(context, "get_skills_index")
            if instructions.ok and instructions.content.strip():
                parts.append(self._format_instructions(instructions))
            if skills.ok and skills.content.strip():
                parts.append(
                    "Навыки в рабочей папке (имя: описание). Полный текст навыка загружает "
                    "инструмент load_skill:\n" + skills.content
                )
        except CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - без инструкций чат продолжает работать
            log.warning("Не удалось загрузить инструкции: %s", type(exc).__name__)
            parts = []

        loaded = tuple(parts)
        self._remember(context.task_id, loaded)
        return loaded

    async def _call(self, context: ExecutionContext, tool: str) -> Any:
        return await self._runtime.execute_tool(
            user_id=context.user_id,
            task_id=context.task_id,
            tool_name=tool,
            arguments={},
            conversation_id=context.conversation_id,
            traceparent=context.traceparent,
        )

    @staticmethod
    def _format_instructions(result: Any) -> str:
        text = "Инструкции проекта из AGENTS.md в рабочей папке пользователя:\n" + result.content
        nested = (result.metadata or {}).get("nested") or []
        if nested:
            text += (
                f"\n\nВ подпапках есть свои AGENTS.md ({len(nested)}). Их правила придут вместе "
                "с результатами инструментов и приоритетнее этих."
            )
        return text

    def _remember(self, task_id: str, value: tuple[str, ...]) -> None:
        self._cache[task_id] = value
        self._cache.move_to_end(task_id)
        while len(self._cache) > self._max:
            self._cache.popitem(last=False)

    def forget(self, task_id: str) -> None:
        """Задача завершена: кэш больше не нужен."""
        self._cache.pop(task_id, None)

    def invalidate_cache(self, task_id: str) -> None:
        """Инструкции могли измениться: перечитать при следующей итерации."""
        self._cache.pop(task_id, None)

    async def on_compacted(self, context: ExecutionContext) -> None:
        """Контекст сжат: вложенные инструкции из истории пропали, показать заново."""
        self._cache.pop(context.task_id, None)
        if not self.enabled:
            return
        try:
            await self._call(context, "reset_instructions")
        except CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("Не удалось сбросить состояние инструкций: %s", type(exc).__name__)


# ------------------------------------------------------------------------ регистрация


def _make_handler(
    name: str, runtime: Any, loader: SandboxInstructionLoader | None
) -> Callable[[JsonObject, ExecutionContext], Awaitable[ToolResult]]:
    async def handler(arguments: JsonObject, context: ExecutionContext) -> ToolResult:
        context.check_cancelled()
        try:
            if name == SHELL_TOOL:
                # `run_shell` не идёт через runner, поэтому проверку «можно ли вообще
                # запускать» (папка не заполнена) участника 3 делаем здесь, до команды.
                check = await runtime.check_operation(user_id=context.user_id, action="shell")
                if not check.allowed:
                    return _failure(check.error_code or "quota_exceeded", check.message or "Запуск запрещён")
                timeout = arguments.get("timeout")
                result = await runtime.run_shell(
                    user_id=context.user_id,
                    task_id=context.task_id,
                    command=arguments["command"],
                    shell=arguments.get("shell", "bash"),
                    cwd=arguments.get("cwd"),
                    timeout_seconds=timeout if isinstance(timeout, int) else None,
                    conversation_id=context.conversation_id,
                    traceparent=context.traceparent,
                )
                return ToolResult(data=_shell_data(result))

            result = await runtime.execute_tool(
                user_id=context.user_id,
                task_id=context.task_id,
                tool_name=name,
                arguments=dict(arguments),
                conversation_id=context.conversation_id,
                traceparent=context.traceparent,
            )
        except CancelledError:
            raise
        except RuntimeFailure as exc:
            return _failure(exc.code, str(exc))
        except Exception as exc:  # noqa: BLE001 - наружу уходит только код и общий текст
            log.error("Инструмент %s упал: %s", name, type(exc).__name__)
            return _failure("tool_error", "Ошибка при выполнении инструмента.")

        if not result.ok:
            return _failure(result.error_code or "tool_error", result.content)
        if loader is not None and _touches_instructions(result):
            loader.invalidate_cache(context.task_id)
        return ToolResult(data=_tool_data(result))

    handler.__name__ = f"sandbox_{name}"
    return handler


def register_sandbox_tools(
    registry: Any,
    runtime: Any,
    *,
    specs: Iterable[Mapping[str, Any]] | None = None,
    loader: SandboxInstructionLoader | None = None,
) -> list[str]:
    """Регистрирует доступные инструменты песочницы; возвращает их имена."""
    definitions: list[ToolDefinition] = []
    for spec in tool_specs() if specs is None else specs:
        if spec.get("executor") != "sandbox" or not spec.get("available", True):
            continue
        name = str(spec["name"])
        definitions.append(
            ToolDefinition(
                name=name,
                description=str(spec["description"]),
                parameters=dict(spec["parameters"]),
                handler=_make_handler(name, runtime, loader),
            )
        )
    registry.register_many(definitions)
    return [definition.name for definition in definitions]


__all__ = [
    "SandboxInstructionLoader",
    "clip_middle",
    "register_sandbox_tools",
]
