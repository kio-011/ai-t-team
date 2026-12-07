"""Reference tool-runner для sandbox-образа.

П3 запускает этот harness внутри контейнера, П2 регистрирует в нём свои
handler'ы. Контракт:
  stdin/env: NEMO_TOOL_REQUEST = base64(JSON {tool, arguments, workdir,
             user_id, task_id})
  stdout:    JSON {ok, content, error_code, truncated, extra_instructions,
             metadata}

Пример для П2:

    from runtime.tool_runner import main
    from runtime.schemas import ToolResult

    def read_file(args, ctx):
        path = ctx.workdir + "/" + args["path"]
        return ToolResult.success(open(path, encoding="utf-8").read())

    raise SystemExit(main({"read_file": read_file}))
"""

from __future__ import annotations

import base64
import json
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, TextIO

from runtime.schemas import ToolResult


class ToolRequestError(ValueError):
    code = "invalid_request"


@dataclass(slots=True)
class ToolContext:
    user_id: str
    task_id: str
    workdir: str


Handler = Callable[[dict[str, Any], ToolContext], ToolResult]


def decode_request(raw: str | None = None) -> dict[str, Any]:
    value = raw if raw is not None else os.environ.get("NEMO_TOOL_REQUEST")
    if not value:
        raise ToolRequestError("NEMO_TOOL_REQUEST не задан")
    try:
        decoded = base64.b64decode(value.encode("ascii"))
        payload = json.loads(decoded)
    except (ValueError, UnicodeError) as exc:
        raise ToolRequestError(f"Некорректный base64/JSON запроса: {exc}") from exc
    if not isinstance(payload, dict):
        raise ToolRequestError("Запрос должен быть JSON-объектом")
    tool = payload.get("tool")
    if not isinstance(tool, str) or not tool.strip():
        raise ToolRequestError("Поле tool обязательно")
    arguments = payload.get("arguments", {})
    if not isinstance(arguments, dict):
        raise ToolRequestError("Поле arguments должно быть объектом")
    return payload


def context_from_request(request: Mapping[str, Any]) -> ToolContext:
    return ToolContext(
        user_id=str(request.get("user_id") or ""),
        task_id=str(request.get("task_id") or ""),
        workdir=str(request.get("workdir") or "/workspace"),
    )


def emit(result: ToolResult, stream: TextIO | None = None) -> None:
    print(
        json.dumps(result.to_dict(), ensure_ascii=False),
        file=stream or sys.stdout,
    )


def run(
    handlers: Mapping[str, Handler],
    request: Mapping[str, Any],
    *,
    stream: TextIO | None = None,
) -> int:
    tool = str(request["tool"])
    context = context_from_request(request)
    handler = handlers.get(tool)
    if handler is None:
        result = ToolResult.failure(
            f"Инструмент '{tool}' не зарегистрирован в tool-runner",
            error_code="tool_not_found",
        )
    else:
        try:
            result = handler(dict(request.get("arguments") or {}), context)
        except Exception as exc:  # noqa: BLE001 - ошибки инструмента возвращаем как данные
            result = ToolResult.failure(
                f"Ошибка инструмента '{tool}': {exc}",
                error_code="tool_error",
            )
    emit(result, stream)
    return 0 if result.ok else 1


def main(handlers: Mapping[str, Handler]) -> int:
    try:
        request = decode_request()
    except ToolRequestError as exc:
        emit(ToolResult.failure(str(exc), error_code="invalid_request"))
        return 2
    return run(handlers, request)


if __name__ == "__main__":
    print(
        "No handlers registered. Import runtime.tool_runner.main() from "
        "nemo_tools.runner and register P2 handlers.",
        file=sys.stderr,
    )
    raise SystemExit(2)
