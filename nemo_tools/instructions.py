"""Инструкции проекта (`AGENTS.md`): корневой файл и вложенные по пути файла.

* `get_instructions` отдаёт ядру корневой `AGENTS.md` один раз на задачу.
* Вложенные `AGENTS.md` подмешиваются в `extra_instructions` результатов
  `read_file`, `write_file`, `edit_file`, когда инструмент касается файла в такой
  папке и в этой задаче её инструкции ещё не показывались. Ближайший к файлу
  главнее корневого и более общих.
* «Что уже показано» хранится в файле `<NEMO_STATE_DIR>/<task_id>.json`
  (по умолчанию `/tmp/nemo_state`): runner запускается отдельным процессом на
  каждый вызов, память процесса между вызовами не живёт. Если файл потерян,
  инструкции просто показываются заново.
* Текст инструкций это данные проекта: он не исполняется и права не расширяет.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nemo_tools.context import Handler, ToolContext, tool_handler
from nemo_tools.errors import ToolError
from nemo_tools.limits import content_budget, json_size, truncate_for_json
from nemo_tools.paths import normalize_relative, resolve_in_workspace
from nemo_tools.result import ToolResult
from nemo_tools.write_tools import atomic_write

AGENTS_NAME = "AGENTS.md"
MAX_AGENTS_BYTES = 8 * 1024
# Сколько JSON-байт всех вложенных инструкций допустимо в одном ответе инструмента.
MAX_EXTRA_JSON_BYTES = 14 * 1024
_MIN_RESULT_BYTES = 2048
_MAX_NESTED_LISTED = 20
_SKIP_DIRS = frozenset({"node_modules", "__pycache__"})
_TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_TRUNCATED_NOTE = "\n...[AGENTS.md обрезан до 8 КБ]"
_EXTRA_HINT = "\n...[вложенные инструкции обрезаны]"

Signature = tuple[int, int]  # (st_mtime_ns, st_size)


# ------------------------------------------------------------------------ состояние


def state_dir() -> Path:
    return Path(os.environ.get("NEMO_STATE_DIR", "/tmp/nemo_state"))


def _state_path(task_id: str) -> Path:
    if _TASK_ID.fullmatch(task_id or ""):
        name = task_id
    else:
        name = "h-" + hashlib.sha256((task_id or "").encode("utf-8", "replace")).hexdigest()[:32]
    return state_dir() / f"{name}.json"


def load_state(task_id: str) -> dict[str, Signature]:
    """Что уже показано в этой задаче: путь AGENTS.md → сигнатура файла."""
    try:
        raw = json.loads(_state_path(task_id).read_text(encoding="utf-8"))
        shown = raw["shown"]
        return {
            str(path): (int(sig[0]), int(sig[1]))
            for path, sig in shown.items()
            if isinstance(sig, list) and len(sig) == 2
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def save_state(task_id: str, shown: dict[str, Signature]) -> bool:
    """Сохраняет состояние; при любой ошибке возвращает False и ничего не ломает."""
    path = _state_path(task_id)
    payload = {"shown": {key: list(sig) for key, sig in shown.items()}}
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(path, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    except (OSError, ToolError):
        return False
    return True


def clear_state(task_id: str) -> bool:
    try:
        _state_path(task_id).unlink()
    except FileNotFoundError:
        return False
    except OSError:
        return False
    return True


# ------------------------------------------------------------------- чтение файлов


@dataclass(frozen=True, slots=True)
class AgentsFile:
    relative: str
    text: str
    truncated: bool
    signature: Signature


def read_agents(workdir: str, relative: str) -> AgentsFile | None:
    """Читает `AGENTS.md` по относительному пути; нечитаемый или пустой файл даёт None."""
    try:
        resolved = resolve_in_workspace(workdir, relative)
        info = resolved.absolute.stat()
        if not resolved.absolute.is_file():
            return None
        with resolved.absolute.open("rb") as handle:
            data = handle.read(MAX_AGENTS_BYTES + 1)
    except (ToolError, OSError):
        return None

    truncated = len(data) > MAX_AGENTS_BYTES
    text = data[:MAX_AGENTS_BYTES].decode("utf-8", errors="replace").strip()
    if not text:
        return None
    if truncated:
        text += _TRUNCATED_NOTE
    return AgentsFile(
        relative=resolved.relative,
        text=text,
        truncated=truncated,
        signature=(info.st_mtime_ns, info.st_size),
    )


def _parent_dirs(relative_file: str) -> list[str]:
    """Каталоги от корня вниз до папки файла, без самого корня: a/b/c.txt → [a, a/b]."""
    try:
        normalized = normalize_relative(relative_file)
    except ToolError:
        return []
    parts = normalized.split("/")[:-1]
    return ["/".join(parts[: i + 1]) for i in range(len(parts))]


# ---------------------------------------------------------- вложенные инструкции


@dataclass(frozen=True, slots=True)
class NestedExtra:
    text: str
    entries: dict[str, Signature]


def _nested_extra(ctx: ToolContext, path_arg: str) -> NestedExtra | None:
    dirs = _parent_dirs(path_arg)
    if not dirs:
        return None
    shown = load_state(ctx.task_id)
    fresh: list[AgentsFile] = []
    for directory in dirs:
        found = read_agents(ctx.workdir, f"{directory}/{AGENTS_NAME}")
        if found is not None and shown.get(found.relative) != found.signature:
            fresh.append(found)
    if not fresh:
        return None

    blocks = [
        f"### Инструкции проекта: {item.relative} "
        f"(действуют для файлов в {item.relative.rsplit('/', 1)[0]}/ "
        "и приоритетнее более общих)\n" + item.text
        for item in fresh  # от общего к частному: ближайший к файлу идёт последним
    ]
    text, _ = truncate_for_json("\n\n".join(blocks), MAX_EXTRA_JSON_BYTES, hint=_EXTRA_HINT)
    return NestedExtra(text=text, entries={item.relative: item.signature for item in fresh})


def with_nested_instructions(handler: Handler) -> Handler:
    """Подмешивает вложенные `AGENTS.md` в результат инструмента, работающего с путём.

    Место под инструкции вычитается из бюджета ответа до вызова инструмента, чтобы
    весь результат остался в лимите ядра. Инструкции помечаются показанными только
    после успешного ответа. Любая ошибка загрузки инструкций не ломает сам инструмент.
    """

    def wrapper(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        path = args.get("path") if isinstance(args, dict) else None
        extra = None
        if isinstance(path, str):
            try:
                extra = _nested_extra(ctx, path)
            except Exception:  # noqa: BLE001 - инструкции вторичны, инструмент важнее
                extra = None
        if extra is None:
            return handler(args, ctx)

        reduced = max(ctx.limits.max_result_bytes - json_size(extra.text), _MIN_RESULT_BYTES)
        inner = dataclasses.replace(
            ctx, limits=dataclasses.replace(ctx.limits, max_result_bytes=reduced)
        )
        result = handler(args, inner)
        if result.ok:
            result.extra_instructions = extra.text
            save_state(ctx.task_id, {**load_state(ctx.task_id), **extra.entries})
        return result

    wrapper.__name__ = getattr(handler, "__name__", "handler")
    wrapper.__doc__ = getattr(handler, "__doc__", None)
    return wrapper


# -------------------------------------------------------------- служебные вызовы


def _list_nested(workdir: str, max_entries: int) -> tuple[list[str], bool]:
    """Находит вложенные AGENTS.md (без корня); обход ограничен и не заходит в ссылки."""
    try:
        root = Path(workdir).resolve(strict=True)
    except OSError:
        return [], False
    found: list[str] = []
    scanned = 0
    for current, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            name
            for name in dirnames
            if not name.startswith(".")
            and name not in _SKIP_DIRS
            and not Path(current, name).is_symlink()
        )
        scanned += len(dirnames) + len(filenames)
        if Path(current) != root and AGENTS_NAME in filenames:
            found.append(Path(current, AGENTS_NAME).relative_to(root).as_posix())
            if len(found) >= _MAX_NESTED_LISTED:
                return found, True
        if scanned >= max_entries:
            return found, True
    return found, False


@tool_handler
def get_instructions(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    """Корневой `AGENTS.md` для ядра; вложенные только перечисляются."""
    del args
    root_file = read_agents(ctx.workdir, AGENTS_NAME)
    nested, cut = _list_nested(ctx.workdir, ctx.limits.scan_max_entries)
    metadata: dict[str, Any] = {
        "sources": [root_file.relative] if root_file else [],
        "nested": nested,
        "priority": "ближайший к файлу AGENTS.md главнее корневого",
    }
    if cut:
        metadata["nested_truncated"] = True
    if root_file is None:
        return ToolResult.success("", metadata=metadata)

    budget = content_budget(
        ctx.limits, {"sources": [AGENTS_NAME], "nested": nested, "priority": metadata["priority"]}
    )
    text, cut_text = truncate_for_json(root_file.text, budget, hint=_TRUNCATED_NOTE)
    return ToolResult.success(
        text, truncated=root_file.truncated or cut_text, metadata=metadata
    )


@tool_handler
def reset_instructions(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    """Забывает, какие вложенные инструкции уже показаны (например, после сжатия контекста)."""
    task_id = args.get("task_id") if isinstance(args.get("task_id"), str) else ctx.task_id
    removed = clear_state(task_id)
    return ToolResult.success(
        "Состояние инструкций сброшено" if removed else "Состояние инструкций уже пусто",
        metadata={"reset": removed},
    )


INTERNAL_HANDLERS: dict[str, Handler] = {
    "get_instructions": get_instructions,
    "reset_instructions": reset_instructions,
}

__all__ = [
    "AGENTS_NAME",
    "INTERNAL_HANDLERS",
    "MAX_AGENTS_BYTES",
    "clear_state",
    "get_instructions",
    "load_state",
    "read_agents",
    "reset_instructions",
    "save_state",
    "state_dir",
    "with_nested_instructions",
]
