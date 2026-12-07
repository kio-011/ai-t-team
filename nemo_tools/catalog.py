"""Каталог инструментов для модели: описания в формате `ToolSpec` участника 3.

Это данные без логики: имя, описание, JSON Schema параметров и признаки
доступности. Склейка (кто и как превращает их в `ToolDefinition` ядра) лежит вне
пакета. `run_shell` описан здесь, но выполняет его песочница участника 3, а не
этот пакет.

Схемы строгие (`additionalProperties: false`): ядро проверяет аргументы по ним
до вызова, а обработчики сверх этого проверяют типы сами.
"""

from __future__ import annotations

import copy
from typing import Any

EXECUTOR = "sandbox"
SHELL_TOOL = "run_shell"

_PATH_NOTE = "Путь относительный, от корня рабочей папки."


def _object(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return schema


def _spec(name: str, description: str, parameters: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "parameters": parameters,
        "executor": EXECUTOR,
        "available": True,
        "unavailable_reason": None,
    }


_SPECS: tuple[dict[str, Any], ...] = (
    _spec(
        "read_file",
        "Читает текстовый файл (UTF-8) из рабочей папки. Большой файл отдаётся порциями: "
        "если в ответе есть next_offset, вызовите инструмент снова с этим offset. "
        "offset и limit считаются в байтах. " + _PATH_NOTE,
        _object(
            {
                "path": {"type": "string", "minLength": 1, "description": "Путь к файлу."},
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "С какого байта читать (по умолчанию 0).",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Сколько байт прочитать не больше (по умолчанию сколько влезет).",
                },
            },
            ["path"],
        ),
    ),
    _spec(
        "list_dir",
        "Показывает содержимое каталога деревом: сначала каталоги, потом файлы с размерами. "
        "По умолчанию один уровень. " + _PATH_NOTE,
        _object(
            {
                "path": {
                    "type": "string",
                    "description": "Каталог (по умолчанию корень рабочей папки).",
                },
                "depth": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 3,
                    "description": "Сколько уровней показать, от 1 до 3 (по умолчанию 1).",
                },
            }
        ),
    ),
    _spec(
        "find_files",
        "Ищет файлы по шаблону имени (* и ?, регистр учитывается). Шаблон без / сравнивается "
        "с именем файла на любой глубине, например *.py. Шаблон со / сравнивается с путём "
        "от каталога поиска. Возвращает пути от корня рабочей папки.",
        _object(
            {
                "pattern": {"type": "string", "minLength": 1, "description": "Шаблон имени."},
                "path": {
                    "type": "string",
                    "description": "Каталог, где искать (по умолчанию корень).",
                },
            },
            ["pattern"],
        ),
    ),
    _spec(
        "search_text",
        "Ищет подстроку (не регулярное выражение) внутри текстовых файлов каталога или в "
        "одном файле. Возвращает строки вида путь:номер: текст. Бинарные и очень большие "
        "файлы пропускаются.",
        _object(
            {
                "query": {"type": "string", "minLength": 1, "description": "Что искать."},
                "path": {
                    "type": "string",
                    "description": "Каталог или файл (по умолчанию вся рабочая папка).",
                },
                "ignore_case": {
                    "type": "boolean",
                    "description": "Не различать регистр (по умолчанию нет).",
                },
            },
            ["query"],
        ),
    ),
    _spec(
        "write_file",
        "Создаёт файл или полностью перезаписывает существующий. Недостающие папки создаются. "
        "Запись атомарная: при сбое прежний файл остаётся целым. Содержимое за один вызов не "
        "больше 64 КБ (для русского текста около 30 000 символов); большие файлы собирайте "
        "через run_shell. " + _PATH_NOTE,
        _object(
            {
                "path": {"type": "string", "minLength": 1, "description": "Путь к файлу."},
                "content": {"type": "string", "description": "Полное новое содержимое файла."},
            },
            ["path", "content"],
        ),
    ),
    _spec(
        "edit_file",
        "Заменяет фрагмент текста в существующем файле. old_text должен встречаться в файле "
        "ровно один раз и совпадать символ в символ, включая пробелы и переводы строк; иначе "
        "файл не меняется и приходит ошибка. " + _PATH_NOTE,
        _object(
            {
                "path": {"type": "string", "minLength": 1, "description": "Путь к файлу."},
                "old_text": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Заменяемый фрагмент, встречающийся один раз.",
                },
                "new_text": {
                    "type": "string",
                    "description": "На что заменить (пустая строка удаляет фрагмент).",
                },
            },
            ["path", "old_text", "new_text"],
        ),
    ),
    _spec(
        "load_skill",
        "Загружает полный текст навыка (skills/<имя>/SKILL.md) из рабочей папки. Имена и "
        "описания доступных навыков перечислены в инструкциях. Длинный навык читается "
        "порциями через offset, как read_file.",
        _object(
            {
                "name": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 64,
                    "pattern": "^[A-Za-z0-9][A-Za-z0-9_.-]*$",
                    "description": "Имя навыка (имя его каталога).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "С какого байта читать (по умолчанию 0).",
                },
            },
            ["name"],
        ),
    ),
    _spec(
        SHELL_TOOL,
        "Выполняет команду Bash или PowerShell 7 (shell=powershell) в изолированной Linux-песочнице: рабочая папка пользователя "
        "подключена как /workspace, сети нет, права ограничены, у команды есть тайм-аут. "
        "Подходит для запуска программ, тестов и обработки файлов. Windows-специфичные cmdlets недоступны. Вывод может быть обрезан.",
        _object(
            {
                "command": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 20000,
                    "description": "Команда выбранной оболочки. Для PowerShell укажи shell=powershell.",
                },
                "shell": {
                    "type": "string",
                    "enum": ["bash", "powershell"],
                    "default": "bash",
                    "description": "Оболочка: bash (по умолчанию) или PowerShell 7. Обе работают внутри контейнера.",
                },
                "cwd": {
                    "type": "string",
                    "description": "Каталог запуска, относительный путь в рабочей папке.",
                },
                "timeout": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 600,
                    "description": "Тайм-аут в секундах (по умолчанию задаёт песочница).",
                },
            },
            ["command"],
        ),
    ),
)


def tool_specs() -> list[dict[str, Any]]:
    """Копия каталога: вызывающий может менять её, не портя оригинал."""
    return copy.deepcopy(list(_SPECS))


TOOL_NAMES = tuple(spec["name"] for spec in _SPECS)

__all__ = ["EXECUTOR", "SHELL_TOOL", "TOOL_NAMES", "tool_specs"]
