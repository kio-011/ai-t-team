"""Общая таблица обработчиков: имя инструмента → функция.

`HANDLERS` это инструменты для модели. `INTERNAL_HANDLERS` это служебные вызовы
для ядра и склейки (загрузка инструкций): модели они не показываются.
Инструменты, работающие с путём файла, обёрнуты так, чтобы подмешивать вложенные
`AGENTS.md` (см. `nemo_tools.instructions`).
"""

from __future__ import annotations

from nemo_tools import instructions, read_tools, skills, write_tools
from nemo_tools.context import Handler

_WITH_NESTED_INSTRUCTIONS = ("read_file", "write_file", "edit_file")

HANDLERS: dict[str, Handler] = {
    **read_tools.HANDLERS,
    **write_tools.HANDLERS,
    **skills.HANDLERS,
}
for _name in _WITH_NESTED_INSTRUCTIONS:
    HANDLERS[_name] = instructions.with_nested_instructions(HANDLERS[_name])

INTERNAL_HANDLERS: dict[str, Handler] = {
    **instructions.INTERNAL_HANDLERS,
    **skills.INTERNAL_HANDLERS,
}

# Инструменты, которые меняют файлы (участник 3 синхронизирует по `changed_paths`).
WRITE_TOOLS = frozenset(write_tools.HANDLERS)

__all__ = ["HANDLERS", "INTERNAL_HANDLERS", "WRITE_TOOLS"]
