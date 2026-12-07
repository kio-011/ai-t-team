"""Единая проверка путей: всё, что делают инструменты, идёт через неё.

Правила нормализации повторяют `runtime.workspace._normalize_relative`
участника 3, чтобы коды ошибок совпадали. Дополнительно проверяется итоговый
путь после раскрытия символических ссылок.

Известное ограничение: между проверкой и открытием файла путь может поменяться
(другой процесс подменит каталог ссылкой). Для этого внутри контейнера нужен
`openat`-подход; в первой версии не делается.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from nemo_tools.errors import INVALID_PATH, NOT_FOUND, PATH_OUTSIDE_WORKSPACE, ToolError


@dataclass(frozen=True, slots=True)
class ResolvedPath:
    absolute: Path
    relative: str  # POSIX-вид от корня workspace; пустая строка означает корень


def normalize_relative(path: object, *, allow_root: bool = False) -> str:
    """Приводит путь к безопасному POSIX-виду внутри workspace."""
    if not isinstance(path, str):
        raise ToolError(INVALID_PATH, "Путь должен быть строкой")
    if "\x00" in path:
        raise ToolError(INVALID_PATH, "Путь содержит недопустимый символ")

    raw = path.replace("\\", "/").strip()
    if not raw and not allow_root:
        raise ToolError(INVALID_PATH, "Путь не может быть пустым")

    pure = PurePosixPath(raw)
    if pure.is_absolute():
        raise ToolError(PATH_OUTSIDE_WORKSPACE, "Абсолютные пути запрещены")

    parts: list[str] = []
    for part in pure.parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise ToolError(PATH_OUTSIDE_WORKSPACE, "Выход за пределы workspace запрещён")
        if ":" in part:
            raise ToolError(INVALID_PATH, "Путь с буквой диска запрещён")
        parts.append(part)

    if not parts:
        if allow_root:
            return ""
        raise ToolError(INVALID_PATH, "Путь указывает на корень workspace")
    return "/".join(parts)


def _workspace_root(workdir: str | Path) -> Path:
    try:
        root = Path(workdir).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ToolError(NOT_FOUND, f"Рабочая папка недоступна: {workdir}") from exc
    if not root.is_dir():
        raise ToolError(NOT_FOUND, f"Рабочая папка не каталог: {workdir}")
    return root


def resolve_in_workspace(
    workdir: str | Path,
    path: object,
    *,
    allow_root: bool = False,
) -> ResolvedPath:
    """Возвращает абсолютный путь внутри workdir или бросает ToolError.

    Символические ссылки раскрываются: ссылка, ведущая наружу, даёт
    `path_outside_workspace`, а ссылка внутри workspace допустима.
    """
    root = _workspace_root(workdir)
    relative = normalize_relative(path, allow_root=allow_root)
    try:
        target = (root / relative).resolve(strict=False) if relative else root
    except (OSError, RuntimeError) as exc:  # петля символических ссылок и подобное
        raise ToolError(INVALID_PATH, f"Некорректный путь: {path}") from exc

    if target != root and not target.is_relative_to(root):
        raise ToolError(PATH_OUTSIDE_WORKSPACE, "Выход за пределы workspace запрещён")
    if target == root and not allow_root:
        raise ToolError(INVALID_PATH, "Путь указывает на корень workspace")
    return ResolvedPath(absolute=target, relative=relative)
