"""Лимиты инструментов и обрезание ответа под лимит ядра.

Участник 1 заменяет результат инструмента ошибкой «слишком большой», если его
JSON (вместе со всеми полями) больше `max_result_bytes` (по умолчанию 32 КБ), а не
обрезает. Поэтому инструменты отдают порцию, которая укладывается в лимит целиком,
а продолжение запрашивается через `next_offset`.

Размер меряем уже в виде JSON-строки: кавычки и переводы строк при
экранировании занимают больше байт, чем в исходном тексте.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

DEFAULT_TRUNCATION_HINT = "\n...[ответ обрезан; запросите остальное через offset и limit]"
_MIN_BUDGET = 64

# Запас на обёртку участника 1 (`{"data": ..., "error": null}`) и расхождения в форматировании.
WRAPPER_MARGIN = 1024


@dataclass(frozen=True, slots=True)
class Limits:
    max_file_bytes: int = 10 * 1024 * 1024
    quota_bytes: int = 100 * 1024 * 1024
    max_read_bytes: int = 2 * 1024 * 1024
    # Весь результат целиком (JSON со всеми полями), потолок ядра 32 КБ.
    max_result_bytes: int = 30 * 1024
    list_max_depth: int = 3
    list_max_entries: int = 200
    search_max_matches: int = 50
    scan_max_entries: int = 20_000

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Limits:
        """Читает переопределения из переменных окружения; битые значения игнорируются."""
        source = os.environ if env is None else env
        defaults = cls()

        def value(name: str, default: int) -> int:
            raw = source.get(name)
            if raw is None:
                return default
            try:
                parsed = int(raw)
            except ValueError:
                return default
            return parsed if parsed > 0 else default

        return cls(
            max_file_bytes=value("NEMO_WORKSPACE_MAX_FILE_BYTES", defaults.max_file_bytes),
            quota_bytes=value("NEMO_WORKSPACE_QUOTA_BYTES", defaults.quota_bytes),
            max_read_bytes=value("NEMO_WORKSPACE_MAX_READ_BYTES", defaults.max_read_bytes),
            max_result_bytes=value("NEMO_TOOL_MAX_RESULT_BYTES", defaults.max_result_bytes),
            list_max_depth=value("NEMO_TOOL_LIST_MAX_DEPTH", defaults.list_max_depth),
            list_max_entries=value("NEMO_TOOL_LIST_MAX_ENTRIES", defaults.list_max_entries),
            search_max_matches=value(
                "NEMO_TOOL_SEARCH_MAX_MATCHES", defaults.search_max_matches
            ),
            scan_max_entries=value("NEMO_TOOL_SCAN_MAX_ENTRIES", defaults.scan_max_entries),
        )


def json_size(text: str) -> int:
    """Размер строки в байтах после JSON-кодирования (UTF-8, без ensure_ascii)."""
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8", errors="replace"))


def content_budget(limits: Limits, metadata: Mapping[str, Any] | None = None) -> int:
    """Сколько JSON-байт остаётся на текст результата.

    Из лимита на весь результат вычитаются остальные поля (`ok`, `error_code`,
    `metadata` и другие, в худшем виде: `truncated = true`) и запас на обёртку ядра.
    Для `metadata` передавайте образец с самыми длинными значениями.
    """
    probe = {
        "ok": True,
        "content": "",
        "error_code": None,
        "truncated": True,
        "extra_instructions": None,
        "metadata": dict(metadata or {}),
    }
    overhead = len(json.dumps(probe, ensure_ascii=False).encode("utf-8"))
    return max(limits.max_result_bytes - overhead - WRAPPER_MARGIN, _MIN_BUDGET)


def truncate_for_json(
    text: str,
    max_json_bytes: int,
    *,
    hint: str = DEFAULT_TRUNCATION_HINT,
) -> tuple[str, bool]:
    """Обрезает текст так, чтобы его JSON-представление не превышало лимит.

    Возвращает (текст, обрезан ли он). К обрезанному тексту добавляется `hint`.
    Режет по символам, поэтому многобайтные символы не ломаются.
    """
    if max_json_bytes < _MIN_BUDGET:
        raise ValueError(f"Лимит должен быть не меньше {_MIN_BUDGET} байт")
    if json_size(text) <= max_json_bytes:
        return text, False

    if json_size(hint) > max_json_bytes:
        hint = ""

    low, high = 0, len(text)
    while low < high:  # наибольшая длина префикса, которая вместе с подсказкой влезает
        middle = (low + high + 1) // 2
        if json_size(text[:middle] + hint) <= max_json_bytes:
            low = middle
        else:
            high = middle - 1
    return text[:low] + hint, True
