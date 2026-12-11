"""Реестр и последовательное выполнение структурированных вызовов инструментов."""

from __future__ import annotations

import asyncio
import json
import math
import re
from collections.abc import Collection, Iterable, Sequence
from copy import deepcopy
from dataclasses import asdict, dataclass, replace

from jsonschema import Draft202012Validator, SchemaError
from jsonschema.protocols import Validator
from jsonschema.validators import validator_for
from referencing import Registry
from referencing.exceptions import Unresolvable

from observability.tracing import mark_span_error, set_span_attributes, span

from .contracts import (
    ErrorInfo,
    ExecutionContext,
    JsonObject,
    JsonValue,
    Message,
    ToolCall,
    ToolDefinition,
    ToolHandler,
    ToolResult,
)
from .errors import AsyncTimeoutError

_TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


@dataclass(frozen=True)
class _RegisteredTool:
    definition: ToolDefinition
    validator: Validator

    def snapshot(self) -> ToolDefinition:
        return replace(self.definition, parameters=deepcopy(self.definition.parameters))


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, _RegisteredTool] = {}

    def register(self, definition: ToolDefinition) -> None:
        self.register_many((definition,))

    def register_many(self, definitions: Iterable[ToolDefinition]) -> None:
        """Добавить группу инструментов целиком после проверки всех схем."""
        pending: dict[str, _RegisteredTool] = {}
        for definition in definitions:
            name = definition.name
            if not isinstance(name, str) or not _TOOL_NAME.fullmatch(name):
                raise ValueError("Имя инструмента должно содержать от 1 до 64 латинских букв, цифр, '-' или '_'.")
            if name in self._tools or name in pending:
                raise ValueError(f"Инструмент {name} уже зарегистрирован.")
            if not isinstance(definition.description, str) or not callable(definition.handler):
                raise ValueError(f"Инструменту {name} нужны описание и обработчик.")

            schema = deepcopy(definition.parameters)
            if not isinstance(schema, dict) or schema.setdefault("type", "object") != "object":
                raise ValueError(f"Параметры инструмента {name} должны описывать JSON-объект.")
            if "$schema" in schema and not isinstance(schema["$schema"], str):
                raise ValueError(f"Инструмент {name} должен задавать диалект JSON Schema строкой.")
            validator_type = (
                validator_for(schema, default=None)
                if "$schema" in schema
                else Draft202012Validator
            )
            if validator_type is None:
                raise ValueError(f"Инструмент {name} использует неизвестный диалект JSON Schema.")
            try:
                validator_type.check_schema(schema)
            except SchemaError as exc:
                raise ValueError(f"Некорректная JSON Schema инструмента {name}.") from exc

            # Ссылки на схемы разрешаются внутри переданных документов.
            validator = validator_type(schema, registry=Registry())
            pending[name] = _RegisteredTool(replace(definition, parameters=schema), validator)
        self._tools.update(pending)

    def get(self, name: str) -> ToolDefinition | None:
        entry = self._tools.get(name)
        return entry.snapshot() if entry is not None else None

    def definitions(
        self, *, allowed_names: Collection[str] | None = None,
    ) -> tuple[ToolDefinition, ...]:
        available = None if allowed_names is None else frozenset(allowed_names)
        return tuple(
            entry.snapshot()
            for name, entry in self._tools.items()
            if available is None or name in available
        )


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("JSON-число должно быть конечным.")
    return number


def _unique_object(items: list[tuple[str, JsonValue]]) -> JsonObject:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("JSON-объект содержит повторяющиеся поля.")
    return result


def _failure(code: str, message: str) -> ToolResult:
    return ToolResult(error=ErrorInfo(code, message))


def _result_json(result: ToolResult) -> str:
    payload = {
        "data": result.data,
        "error": asdict(result.error) if result.error is not None else None,
    }
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


_RESULT_LIMIT = _result_json(
    _failure("tool_result_limit", "Результат инструмента слишком большой."),
).encode("utf-8")


class ToolExecutor:
    def __init__(
        self,
        registry: ToolRegistry,
        *,
        timeout: float = 30.0,
        max_argument_bytes: int = 64 * 1024,
        max_result_bytes: int = 32 * 1024,
    ) -> None:
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Тайм-аут инструмента должен быть положительным и конечным.")
        if max_argument_bytes < 2 or max_result_bytes < len(_RESULT_LIMIT):
            raise ValueError("Лимиты должны вмещать JSON-объект аргументов и сообщение об ошибке.")
        self._registry = registry
        self._timeout = timeout
        self._max_argument_bytes = max_argument_bytes
        self._max_result_bytes = max_result_bytes

    def definitions(
        self, *, allowed_names: Collection[str] | None = None,
    ) -> tuple[ToolDefinition, ...]:
        """Вернуть описания инструментов, доступных для задачи."""
        return self._registry.definitions(allowed_names=allowed_names)

    async def execute(
        self,
        call: ToolCall,
        context: ExecutionContext,
        *,
        allowed_names: Collection[str] | None = None,
    ) -> Message:
        """Выполнить один вызов и сформировать сообщение tool для модели."""
        context.check_cancelled()
        available = None if allowed_names is None else frozenset(allowed_names)
        with span(f"tool.{call.name[:64]}", {"tool.name": call.name[:64]}) as tool_span:
            result = await self._execute(call, context, available)
            set_span_attributes(tool_span, **{"tool.ok": result.error is None})
            if result.error is not None:
                mark_span_error(tool_span, result.error.code)
        try:
            content = _result_json(result).encode("utf-8")
        except (TypeError, ValueError, RecursionError):
            content = _result_json(
                _failure("invalid_tool_result", "Обработчик вернул результат вне формата JSON."),
            ).encode("utf-8")
        if len(content) > self._max_result_bytes:
            content = _RESULT_LIMIT
        return Message("tool", content.decode("utf-8"), tool_call_id=call.id)

    async def execute_many(
        self,
        calls: Sequence[ToolCall],
        context: ExecutionContext,
        *,
        allowed_names: Collection[str] | None = None,
    ) -> tuple[Message, ...]:
        """Выполнить вызовы в порядке ответа модели и связать результаты с их ID."""
        available = None if allowed_names is None else frozenset(allowed_names)
        results = []
        for call in calls:
            results.append(await self.execute(call, context, allowed_names=available))
        return tuple(results)

    async def _execute(
        self, call: ToolCall, context: ExecutionContext, allowed: frozenset[str] | None,
    ) -> ToolResult:
        entry = self._registry._tools.get(call.name)
        if entry is None:
            return _failure("unknown_tool", "Инструмент не зарегистрирован.")
        if allowed is not None and call.name not in allowed:
            return _failure("tool_not_allowed", "Инструмент недоступен для этой задачи.")

        raw = call.arguments_json
        if not isinstance(raw, str):
            return _failure("invalid_arguments", "Аргументы должны быть строкой JSON.")
        try:
            if len(raw.encode("utf-8")) > self._max_argument_bytes:
                return _failure("invalid_arguments", "Превышен лимит размера аргументов.")
            arguments = json.loads(
                raw,
                parse_float=_finite_float,
                parse_constant=_finite_float,
                object_pairs_hook=_unique_object,
            )
        except (ValueError, RecursionError):
            return _failure("invalid_arguments", "Аргументы должны быть корректным JSON.")
        if not isinstance(arguments, dict):
            return _failure("invalid_arguments", "Аргументы должны быть JSON-объектом.")

        try:
            error = next(entry.validator.iter_errors(arguments), None)
        except (Unresolvable, RecursionError, re.error):
            return _failure("invalid_tool_schema", "JSON Schema инструмента не удалось применить.")
        if error is not None:
            return _failure(
                "invalid_arguments",
                f"Аргументы не прошли проверку {error.validator!r} в {error.json_path}.",
            )

        try:
            result = await self._run_handler(entry.definition.handler, arguments, context)
        except (AsyncTimeoutError, TimeoutError):
            return _failure("tool_timeout", "Истёк тайм-аут выполнения инструмента.")
        except Exception:
            return _failure("tool_error", "Ошибка при выполнении инструмента.")
        if not isinstance(result, ToolResult):
            return _failure("invalid_tool_result", "Обработчик должен вернуть ToolResult.")
        return result

    async def _run_handler(
        self, handler: ToolHandler, arguments: JsonObject, context: ExecutionContext,
    ) -> ToolResult:
        work = asyncio.ensure_future(handler(arguments, context))
        cancellation = asyncio.create_task(context.cancel_event.wait())
        try:
            done, _ = await asyncio.wait(
                (work, cancellation), timeout=self._timeout, return_when=asyncio.FIRST_COMPLETED,
            )
            context.check_cancelled()
            if work not in done:
                raise AsyncTimeoutError
            return work.result()
        finally:
            for pending in (work, cancellation):
                if not pending.done():
                    pending.cancel()
            await asyncio.gather(work, cancellation, return_exceptions=True)
