"""Точка входа песочницы: `python -m nemo_tools.runner`.

Протокол участника 3 (`docs/tool-runner.md`):

* запрос: переменная `NEMO_TOOL_REQUEST` = base64(JSON
  `{tool, arguments, workdir, user_id, task_id, conversation_id?, traceparent?}`);
* ответ: **одна** JSON-строка в stdout
  `{ok, content, error_code, truncated, extra_instructions, metadata}`.

Любая ошибка возвращается как результат с `ok = false`, процесс не падает.
Код выхода: 0 успех, 1 ошибка инструмента, 2 некорректный запрос.
Диагностика (трассировка исключений) идёт в stderr, а не в stdout.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import sys
import traceback
from collections.abc import Mapping
from typing import Any, TextIO

from nemo_tools.context import ToolContext
from nemo_tools.errors import INVALID_REQUEST, TOOL_ERROR, TOOL_NOT_FOUND
from nemo_tools.limits import Limits
from nemo_tools.registry import HANDLERS, INTERNAL_HANDLERS
from nemo_tools.result import ToolResult

REQUEST_ENV = "NEMO_TOOL_REQUEST"
# stdout песочницы участника 3 обрезается по `sandbox_max_output_bytes` (по умолчанию 64 КБ):
# обрезанный JSON не разобрать, поэтому длиннее этого ответ не печатаем.
MAX_STDOUT_BYTES = 60_000
DEFAULT_WORKDIR = "/workspace"


class RequestError(ValueError):
    """Запрос runner составлен неверно."""


def decode_request(raw: str | None) -> dict[str, Any]:
    if not raw:
        raise RequestError(f"Переменная {REQUEST_ENV} не задана")
    try:
        payload = json.loads(base64.b64decode(raw.encode("ascii"), validate=True))
    except (binascii.Error, ValueError, UnicodeError) as exc:
        raise RequestError("Некорректный base64/JSON запроса") from exc
    if not isinstance(payload, dict):
        raise RequestError("Запрос должен быть JSON-объектом")
    tool = payload.get("tool")
    if not isinstance(tool, str) or not tool.strip():
        raise RequestError("Поле tool обязательно")
    arguments = payload.get("arguments", {})
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise RequestError("Поле arguments должно быть объектом")
    payload["arguments"] = arguments
    return payload


def _text(value: Any, default: str = "") -> str:
    return value if isinstance(value, str) and value else default


def context_from_request(request: Mapping[str, Any], env: Mapping[str, str]) -> ToolContext:
    return ToolContext(
        user_id=_text(request.get("user_id")),
        task_id=_text(request.get("task_id")),
        workdir=_text(request.get("workdir"), DEFAULT_WORKDIR),
        limits=Limits.from_env(env),
    )


def execute(request: Mapping[str, Any], env: Mapping[str, str] | None = None) -> ToolResult:
    """Выполняет запрос и возвращает результат; исключения превращаются в `tool_error`."""
    source = os.environ if env is None else env
    tool = str(request["tool"])
    handler = HANDLERS.get(tool) or INTERNAL_HANDLERS.get(tool)
    if handler is None:
        return ToolResult.failure(
            f"Инструмент '{tool}' не зарегистрирован в tool-runner", error_code=TOOL_NOT_FOUND
        )
    try:
        context = context_from_request(request, source)
        return handler(dict(request.get("arguments") or {}), context)
    except Exception as exc:  # noqa: BLE001 - ошибки инструмента возвращаем как данные
        print(traceback.format_exc(), file=sys.stderr)
        return ToolResult.failure(
            f"Ошибка инструмента '{tool}': {type(exc).__name__}", error_code=TOOL_ERROR
        )


def _dump(result: ToolResult) -> str:
    return json.dumps(result.to_dict(), ensure_ascii=False)


def fit_result(result: ToolResult) -> ToolResult:
    """Слишком длинный ответ заменяется ошибкой: обрезанный JSON песочница не разберёт."""
    if len(_dump(result).encode("utf-8")) <= MAX_STDOUT_BYTES:
        return result
    return ToolResult.failure(
        "Результат инструмента не поместился в вывод песочницы", error_code=TOOL_ERROR
    )


def encode_result(result: ToolResult) -> str:
    """Одна строка JSON (переводы строк внутри текста экранированы)."""
    return _dump(fit_result(result))


def main(
    env: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
) -> int:
    source = os.environ if env is None else env
    out = stdout or sys.stdout
    try:
        request = decode_request(source.get(REQUEST_ENV))
    except RequestError as exc:
        print(encode_result(ToolResult.failure(str(exc), error_code=INVALID_REQUEST)), file=out)
        return 2
    result = fit_result(execute(request, source))
    print(_dump(result), file=out)
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
