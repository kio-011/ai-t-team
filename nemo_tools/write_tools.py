"""Инструменты записи: write_file, edit_file.

Запись атомарная: данные пишутся во временный файл в той же папке, затем
`os.replace` подменяет целевой файл. Если места не хватило или процесс упал,
исходный файл остаётся целым, а временный удаляется.

Оба инструмента возвращают `metadata.changed_paths`: участник 3 использует
список как подсказку, какие файлы проверить по диску. Размерам из ответа он не
доверяет.
"""

from __future__ import annotations

import contextlib
import errno
import os
import stat
import tempfile
import time
from pathlib import Path
from typing import Any

from nemo_tools.args import require_str
from nemo_tools.context import Handler, ToolContext, tool_handler
from nemo_tools.errors import (
    BINARY_FILE,
    FILE_TOO_LARGE,
    INVALID_PATH,
    INVALID_REQUEST,
    QUOTA_EXCEEDED,
    TOOL_ERROR,
    ToolError,
    tool_error_from_os,
)
from nemo_tools.fmt import human_size
from nemo_tools.paths import ResolvedPath, resolve_in_workspace
from nemo_tools.result import ToolResult

_TEMP_PREFIX = ".nemo-"
_TEMP_SUFFIX = ".part"
_DEFAULT_MODE = 0o644
_NO_SPACE = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}


def _encode(text: str, name: str) -> bytes:
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ToolError(INVALID_REQUEST, f"Аргумент '{name}' содержит недопустимые символы") from exc


def _check_size(size: int, limit: int, path: str) -> None:
    if size > limit:
        raise ToolError(
            FILE_TOO_LARGE,
            f"Файл {path} получится {human_size(size)}, лимит {human_size(limit)}",
        )


def _existing_mode(target: Path) -> int | None:
    try:
        info = target.stat()
    except FileNotFoundError:
        return None
    if stat.S_ISDIR(info.st_mode):
        raise ToolError(INVALID_PATH, f"Это каталог, а не файл: {target.name}")
    return stat.S_IMODE(info.st_mode)


def atomic_write(target: Path, data: bytes) -> bool:
    """Атомарно записывает файл. Возвращает True, если файл создан, а не заменён."""
    mode = _existing_mode(target)
    created = mode is None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except (FileExistsError, NotADirectoryError) as exc:
        raise ToolError(INVALID_PATH, "Часть пути уже существует как файл") from exc

    fd, temp_name = tempfile.mkstemp(
        dir=target.parent, prefix=_TEMP_PREFIX, suffix=_TEMP_SUFFIX
    )
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp, _DEFAULT_MODE if mode is None else mode)
        for attempt in range(6):
            try:
                os.replace(temp, target)
                break
            except PermissionError as exc:
                # Concurrent Windows readers/antivirus can briefly deny replacement.
                if os.name != "nt" or exc.winerror not in (5, 32, 33) or attempt == 5:
                    raise
                time.sleep(.01 * (attempt + 1))
    except BaseException as exc:
        with contextlib.suppress(OSError):
            temp.unlink()
        if isinstance(exc, OSError) and exc.errno in _NO_SPACE:
            raise ToolError(
                QUOTA_EXCEEDED, "Не хватает места в рабочей папке, файл не записан"
            ) from exc
        raise
    return created


def _resolve_file(args: dict[str, Any], ctx: ToolContext) -> ResolvedPath:
    return resolve_in_workspace(ctx.workdir, require_str(args, "path"))


# -------------------------------------------------------------------- write_file


@tool_handler
def write_file(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    resolved = _resolve_file(args, ctx)
    data = _encode(require_str(args, "content"), "content")
    _check_size(len(data), ctx.limits.max_file_bytes, resolved.relative)

    created = atomic_write(resolved.absolute, data)
    verb = "Создан" if created else "Перезаписан"
    return ToolResult.success(
        f"{verb} файл {resolved.relative} ({human_size(len(data))})",
        metadata={
            "changed_paths": [resolved.relative],
            "size_bytes": len(data),
            "created": created,
        },
    )


# --------------------------------------------------------------------- edit_file


def _line_ending_hint(text: str, old_text: str) -> str:
    if "\r\n" in text and "\n" in old_text and "\r\n" not in old_text:
        return " В файле переводы строк Windows (\\r\\n), а во фрагменте \\n."
    return ""


@tool_handler
def edit_file(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    resolved = _resolve_file(args, ctx)
    old_text = require_str(args, "old_text")
    new_text = require_str(args, "new_text")
    if not old_text:
        raise ToolError(INVALID_REQUEST, "Аргумент 'old_text' не может быть пустым")
    _encode(old_text, "old_text")
    _encode(new_text, "new_text")

    try:
        info = resolved.absolute.stat()
    except OSError as exc:
        raise tool_error_from_os(exc, resolved.relative) from exc
    if stat.S_ISDIR(info.st_mode):
        raise ToolError(INVALID_PATH, f"Это каталог, а не файл: {resolved.relative}")
    _check_size(info.st_size, ctx.limits.max_file_bytes, resolved.relative)

    try:
        text = resolved.absolute.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolError(
            BINARY_FILE, f"Файл {resolved.relative} не текст в кодировке UTF-8"
        ) from exc
    except OSError as exc:
        raise tool_error_from_os(exc, resolved.relative) from exc

    count = text.count(old_text)
    if count == 0:
        raise ToolError(
            TOOL_ERROR,
            f"Фрагмент не найден в {resolved.relative}.{_line_ending_hint(text, old_text)}",
        )
    if count > 1:
        raise ToolError(
            TOOL_ERROR,
            f"Фрагмент найден {count} раз в {resolved.relative}: "
            "добавьте окружающий текст, чтобы он был единственным",
        )
    if old_text == new_text:
        return ToolResult.success(
            f"Изменений нет: фрагмент совпадает с заменой ({resolved.relative})",
            metadata={"changed_paths": [], "size_bytes": info.st_size},
        )

    data = _encode(text.replace(old_text, new_text, 1), "new_text")
    _check_size(len(data), ctx.limits.max_file_bytes, resolved.relative)
    atomic_write(resolved.absolute, data)
    return ToolResult.success(
        f"Изменён файл {resolved.relative} ({human_size(len(data))})",
        metadata={"changed_paths": [resolved.relative], "size_bytes": len(data)},
    )


HANDLERS: dict[str, Handler] = {
    "write_file": write_file,
    "edit_file": edit_file,
}

__all__ = ["HANDLERS", "atomic_write", "edit_file", "write_file"]
