"""Общая таблица обработчиков: имя инструмента → функция."""

from __future__ import annotations

from nemo_tools.context import Handler
from nemo_tools.read_tools import HANDLERS as READ_HANDLERS
from nemo_tools.write_tools import HANDLERS as WRITE_HANDLERS

HANDLERS: dict[str, Handler] = {**READ_HANDLERS, **WRITE_HANDLERS}

# Инструменты, которые меняют файлы (участник 3 синхронизирует по `changed_paths`).
WRITE_TOOLS = frozenset(WRITE_HANDLERS)

__all__ = ["HANDLERS", "WRITE_TOOLS"]
