"""Контекст вызова инструмента и обёртка-обработчик."""

from __future__ import annotations

import functools
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from nemo_tools.errors import ToolError, tool_error_from_os
from nemo_tools.limits import Limits
from nemo_tools.result import ToolResult


@dataclass(frozen=True, slots=True)
class ToolContext:
    user_id: str
    task_id: str
    workdir: str
    limits: Limits = field(default_factory=Limits)


Handler = Callable[[dict[str, Any], ToolContext], ToolResult]


def tool_handler(func: Handler) -> Handler:
    """Превращает ожидаемые ошибки в `ToolResult`, а не в падение процесса."""

    @functools.wraps(func)
    def wrapper(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            return func(args, ctx)
        except ToolError as error:
            return ToolResult.from_error(error)
        except OSError as exc:
            return ToolResult.from_error(tool_error_from_os(exc))

    return wrapper
