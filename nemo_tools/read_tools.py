"""Инструменты чтения: read_file, list_dir, find_files, search_text.

Все ответы укладываются в лимит ядра вместе со всеми полями JSON. Большой файл
читается порциями: `truncated` и `metadata.next_offset` говорят, есть ли продолжение
и с какого байта читать дальше.
"""

from __future__ import annotations

import codecs
import fnmatch
import os
import stat
from pathlib import Path
from typing import Any

from nemo_tools.args import optional_bool, optional_int, optional_str, require_str
from nemo_tools.context import Handler, ToolContext, tool_handler
from nemo_tools.errors import (
    BINARY_FILE,
    INVALID_PATH,
    INVALID_REQUEST,
    ToolError,
    tool_error_from_os,
)
from nemo_tools.fmt import human_size
from nemo_tools.limits import content_budget, json_size, truncate_for_json
from nemo_tools.paths import ResolvedPath, resolve_in_workspace
from nemo_tools.result import ToolResult

MORE_HINT_PREFIX = "\n...[файл продолжается, прочитайте дальше: offset="
_WORST_NUMBER = 10**15  # образец самого длинного числа для расчёта запаса
_MAX_LINE_CHARS = 300
_BINARY_PROBE_BYTES = 8192


def _more_hint(next_offset: int) -> str:
    return f"{MORE_HINT_PREFIX}{next_offset}]"


def _stat(resolved: ResolvedPath) -> os.stat_result:
    try:
        return resolved.absolute.stat()
    except OSError as exc:
        raise tool_error_from_os(exc, resolved.relative) from exc


def _require_dir(resolved: ResolvedPath, info: os.stat_result) -> None:
    if not stat.S_ISDIR(info.st_mode):
        raise ToolError(INVALID_PATH, f"Это файл, а не каталог: {resolved.relative}")


# --------------------------------------------------------------------- read_file


@tool_handler
def read_file(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    limits = ctx.limits
    path = require_str(args, "path")
    offset = optional_int(args, "offset", default=0, minimum=0) or 0
    limit = optional_int(args, "limit", minimum=1)

    resolved = resolve_in_workspace(ctx.workdir, path)
    info = _stat(resolved)
    if stat.S_ISDIR(info.st_mode):
        raise ToolError(INVALID_PATH, f"Это каталог, а не файл: {resolved.relative}")
    if not stat.S_ISREG(info.st_mode):
        raise ToolError(INVALID_PATH, f"Это не обычный файл: {resolved.relative}")

    size = info.st_size
    if size == 0:
        return ToolResult.success("[файл пуст]", metadata={"size_bytes": 0})
    if offset >= size:
        return ToolResult.success(
            f"[offset={offset} за концом файла: размер {size} байт]",
            metadata={"size_bytes": size},
        )

    probe = {
        "size_bytes": _WORST_NUMBER,
        "offset": _WORST_NUMBER,
        "bytes_returned": _WORST_NUMBER,
        "next_offset": _WORST_NUMBER,
    }
    text_budget = max(
        content_budget(limits, probe) - json_size(_more_hint(_WORST_NUMBER)), 64
    )
    # Больше, чем влезает в ответ, читать незачем: JSON-размер не меньше размера в байтах.
    want = min(limit or limits.max_read_bytes, limits.max_read_bytes, text_budget)

    with resolved.absolute.open("rb") as handle:
        handle.seek(offset)
        data = handle.read(want)

    start = offset
    if offset > 0:  # смещение могло попасть в середину многобайтного символа
        skip = 0
        while skip < min(3, len(data)) and (data[skip] & 0xC0) == 0x80:
            skip += 1
        data, start = data[skip:], start + skip
    if not data:
        raise ToolError(INVALID_REQUEST, "Некорректный offset: нет данных для чтения")
    if b"\x00" in data:
        raise ToolError(BINARY_FILE, "Файл бинарный: чтение поддерживает только текст UTF-8")

    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    try:
        text = decoder.decode(data, final=False)  # неполный символ в конце остаётся «на потом»
        if start + len(data) >= size:
            decoder.decode(b"", final=True)  # а в конце файла неполный символ - ошибка
    except UnicodeDecodeError as exc:
        raise ToolError(
            BINARY_FILE, "Файл не является текстом в кодировке UTF-8"
        ) from exc

    fitted, _ = truncate_for_json(text, text_budget, hint="")
    if not fitted:
        raise ToolError(
            INVALID_REQUEST, "Значение limit слишком мало для одного символа: увеличьте его"
        )
    consumed = len(fitted.encode("utf-8"))
    next_offset = start + consumed

    metadata: dict[str, Any] = {
        "size_bytes": size,
        "offset": start,
        "bytes_returned": consumed,
    }
    if next_offset < size:
        metadata["next_offset"] = next_offset
        return ToolResult.success(
            fitted + _more_hint(next_offset), truncated=True, metadata=metadata
        )
    return ToolResult.success(fitted, metadata=metadata)


# ---------------------------------------------------------------------- list_dir


def _is_real_dir(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


def _walk_listing(
    directory: Path,
    level: int,
    depth: int,
    max_entries: int,
    lines: list[str],
    state: dict[str, Any],
) -> None:
    indent = "  " * (level - 1)
    try:
        with os.scandir(directory) as iterator:
            entries = sorted(iterator, key=lambda e: (not _is_real_dir(e), e.name))
    except OSError:
        lines.append(f"{indent}[нет доступа]")
        return

    for entry in entries:
        if state["count"] >= max_entries:
            state["truncated"] = True
            return
        state["count"] += 1
        if entry.is_symlink():
            lines.append(f"{indent}{entry.name} -> [символическая ссылка]")
        elif _is_real_dir(entry):
            lines.append(f"{indent}{entry.name}/")
            if level < depth:
                _walk_listing(Path(entry.path), level + 1, depth, max_entries, lines, state)
                if state["truncated"]:
                    return
        else:
            try:
                size = entry.stat(follow_symlinks=False).st_size
            except OSError:
                size = 0
            lines.append(f"{indent}{entry.name}  ({human_size(size)})")


@tool_handler
def list_dir(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    limits = ctx.limits
    path = optional_str(args, "path", default=".")
    requested_depth = optional_int(args, "depth", default=1, minimum=1) or 1
    depth = min(requested_depth, limits.list_max_depth)

    resolved = resolve_in_workspace(ctx.workdir, path, allow_root=True)
    _require_dir(resolved, _stat(resolved))

    lines: list[str] = []
    state: dict[str, Any] = {"count": 0, "truncated": False}
    _walk_listing(resolved.absolute, 1, depth, limits.list_max_entries, lines, state)

    if not lines:
        return ToolResult.success("[каталог пуст]", metadata={"entries": 0})
    if state["truncated"]:
        lines.append(
            f"[показаны первые {limits.list_max_entries} записей; "
            "уточните path или уменьшите depth]"
        )
    text, cut = truncate_for_json(
        "\n".join(lines), content_budget(limits, {"entries": _WORST_NUMBER})
    )
    return ToolResult.success(
        text,
        truncated=bool(state["truncated"]) or cut,
        metadata={"entries": state["count"], "depth": depth},
    )


# ------------------------------------------------------------------- find_files


@tool_handler
def find_files(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    limits = ctx.limits
    pattern = require_str(args, "pattern")
    if not pattern.strip():
        raise ToolError(INVALID_REQUEST, "Аргумент 'pattern' не может быть пустым")
    path = optional_str(args, "path", default=".")

    resolved = resolve_in_workspace(ctx.workdir, path, allow_root=True)
    _require_dir(resolved, _stat(resolved))
    root_real = Path(ctx.workdir).resolve()
    use_path = "/" in pattern  # без «/» сравниваем только имя файла

    matches: list[str] = []
    scanned = 0
    truncated = False
    for current, dirnames, filenames in os.walk(resolved.absolute, followlinks=False):
        dirnames.sort()
        filenames.sort()
        scanned += len(dirnames)
        for name in filenames:
            scanned += 1
            if scanned > limits.scan_max_entries:
                truncated = True
                break
            full = Path(current) / name
            candidate = full.relative_to(resolved.absolute).as_posix() if use_path else name
            if fnmatch.fnmatchcase(candidate, pattern):
                if len(matches) >= limits.list_max_entries:
                    truncated = True
                    break
                matches.append(full.relative_to(root_real).as_posix())
        if truncated:
            break

    if not matches:
        text = "[ничего не найдено]"
        if truncated:
            text += "\n[поиск прерван по лимиту просмотра; сузьте path]"
        return ToolResult.success(text, truncated=truncated, metadata={"matches": 0})
    if truncated:
        matches.append("[показаны первые результаты; сузьте pattern или path]")
    text, cut = truncate_for_json(
        "\n".join(matches),
        content_budget(limits, {"matches": _WORST_NUMBER, "scanned": _WORST_NUMBER}),
    )
    return ToolResult.success(
        text,
        truncated=truncated or cut,
        metadata={"matches": min(len(matches), limits.list_max_entries), "scanned": scanned},
    )


# ------------------------------------------------------------------ search_text


@tool_handler
def search_text(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    limits = ctx.limits
    query = require_str(args, "query")
    if not query:
        raise ToolError(INVALID_REQUEST, "Аргумент 'query' не может быть пустым")
    ignore_case = optional_bool(args, "ignore_case")
    path = optional_str(args, "path", default=".")

    resolved = resolve_in_workspace(ctx.workdir, path, allow_root=True)
    info = _stat(resolved)
    root_real = Path(ctx.workdir).resolve()
    needle = query.lower() if ignore_case else query

    def candidates() -> Any:
        if stat.S_ISDIR(info.st_mode):
            for current, dirnames, filenames in os.walk(resolved.absolute, followlinks=False):
                dirnames.sort()
                filenames.sort()
                for name in filenames:
                    yield Path(current) / name
        else:
            yield resolved.absolute

    results: list[str] = []
    skipped_binary = skipped_large = scanned = 0
    note = ""
    for file_path in candidates():
        scanned += 1
        if scanned > limits.scan_max_entries:
            note = "[поиск прерван по лимиту просмотра; сузьте path]"
            break
        if file_path.is_symlink():
            continue
        try:
            size = file_path.stat().st_size
            if size > limits.max_read_bytes:
                skipped_large += 1
                continue
            with file_path.open("rb") as handle:
                if b"\x00" in handle.read(_BINARY_PROBE_BYTES):
                    skipped_binary += 1
                    continue
            try:
                shown = file_path.relative_to(root_real).as_posix()
            except ValueError:
                shown = file_path.name
            with file_path.open("r", encoding="utf-8", errors="replace") as text_handle:
                for number, line in enumerate(text_handle, start=1):
                    haystack = line.lower() if ignore_case else line
                    if needle not in haystack:
                        continue
                    if len(results) >= limits.search_max_matches:
                        note = (
                            f"[показаны первые {limits.search_max_matches} совпадений; "
                            "уточните query или path]"
                        )
                        break
                    shown_line = line.rstrip("\r\n")
                    if len(shown_line) > _MAX_LINE_CHARS:
                        shown_line = shown_line[:_MAX_LINE_CHARS] + "…"
                    results.append(f"{shown}:{number}: {shown_line}")
        except OSError:
            continue
        if note:
            break

    skipped = []
    if skipped_binary:
        skipped.append(f"бинарных файлов пропущено: {skipped_binary}")
    if skipped_large:
        skipped.append(f"слишком больших файлов пропущено: {skipped_large}")

    parts = ["\n".join(results)] if results else ["[ничего не найдено]"]
    if note:
        parts.append(note)
    if skipped:
        parts.append("[" + "; ".join(skipped) + "]")
    text, cut = truncate_for_json(
        "\n".join(parts),
        content_budget(limits, {"matches": _WORST_NUMBER, "files_scanned": _WORST_NUMBER}),
    )
    return ToolResult.success(
        text,
        truncated=bool(note) or cut,
        metadata={"matches": len(results), "files_scanned": scanned},
    )


HANDLERS: dict[str, Handler] = {
    "read_file": read_file,
    "list_dir": list_dir,
    "find_files": find_files,
    "search_text": search_text,
}

__all__ = [
    "HANDLERS",
    "MORE_HINT_PREFIX",
    "find_files",
    "list_dir",
    "read_file",
    "search_text",
]
