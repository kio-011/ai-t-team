"""Навыки: `skills/<имя>/SKILL.md` в рабочей папке пользователя.

* `get_skills_index` отдаёт только имя и описание каждого навыка.
* `load_skill(name)` отдаёт полный текст `SKILL.md` по запросу модели (порциями,
  как `read_file`, если файл не помещается в ответ).

Имя навыка это имя его каталога. Поле `name` в заголовке файла игнорируется,
чтобы модель и каталог не расходились.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from nemo_tools.args import optional_int, require_str
from nemo_tools.context import Handler, ToolContext, tool_handler
from nemo_tools.errors import INVALID_REQUEST, NOT_FOUND, ToolError
from nemo_tools.limits import content_budget, truncate_for_json
from nemo_tools.paths import resolve_in_workspace
from nemo_tools.read_tools import read_file
from nemo_tools.result import ToolResult

SKILLS_DIR = "skills"
SKILL_FILE = "SKILL.md"
MAX_SKILLS = 50
MAX_DESCRIPTION_CHARS = 200
_HEAD_BYTES = 4096
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_KEY = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*(.*)$")


def valid_skill_name(name: object) -> bool:
    return isinstance(name, str) and bool(_NAME.fullmatch(name)) and ".." not in name


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def parse_description(text: str) -> str | None:
    """Описание из заголовка `---`…`---`; без заголовка берётся первая строка текста."""
    lines = text.splitlines()
    body_start = 0
    fields: dict[str, str] = {}
    if lines and lines[0].strip() == "---":
        key: str | None = None
        for index, line in enumerate(lines[1:], start=1):
            if line.strip() == "---":
                body_start = index + 1
                break
            match = _KEY.match(line)
            if match and not line.startswith((" ", "\t")):
                key = match.group(1).lower()
                value = match.group(2).strip()
                fields[key] = "" if value in (">", "|", ">-", "|-") else _unquote(value)
            elif key and line.strip():
                fields[key] = (fields.get(key, "") + " " + line.strip()).strip()
        else:
            body_start = 0
            fields = {}

    description = fields.get("description")
    if not description:
        for line in lines[body_start:]:
            stripped = line.strip().lstrip("#").strip()
            if stripped and stripped != "---":
                description = stripped
                break
    if not description:
        return None
    description = " ".join(description.split())
    if len(description) > MAX_DESCRIPTION_CHARS:
        description = description[: MAX_DESCRIPTION_CHARS - 1].rstrip() + "…"
    return description


def _read_head(path: Path) -> str | None:
    try:
        with path.open("rb") as handle:
            return handle.read(_HEAD_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return None


def list_skills(workdir: str) -> tuple[list[tuple[str, str]], int]:
    """Возвращает (имя, описание) найденных навыков и число пропущенных каталогов."""
    try:
        base = resolve_in_workspace(workdir, SKILLS_DIR)
        entries = sorted(os.scandir(base.absolute), key=lambda entry: entry.name)
    except (ToolError, OSError):
        return [], 0

    skills: list[tuple[str, str]] = []
    skipped = 0
    for entry in entries:
        if not entry.is_dir(follow_symlinks=False):
            continue
        if not valid_skill_name(entry.name):
            skipped += 1
            continue
        try:
            resolved = resolve_in_workspace(workdir, f"{SKILLS_DIR}/{entry.name}/{SKILL_FILE}")
        except ToolError:
            skipped += 1
            continue
        head = _read_head(resolved.absolute) if resolved.absolute.is_file() else None
        description = parse_description(head) if head is not None else None
        if description is None:
            skipped += 1
            continue
        skills.append((entry.name, description))
        if len(skills) >= MAX_SKILLS:
            break
    return skills, skipped


@tool_handler
def get_skills_index(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    del args
    skills, skipped = list_skills(ctx.workdir)
    metadata: dict[str, Any] = {"count": len(skills)}
    if skipped:
        metadata["skipped"] = skipped
    if not skills:
        return ToolResult.success("", metadata=metadata)
    text = "\n".join(f"- {name}: {description}" for name, description in skills)
    fitted, cut = truncate_for_json(text, content_budget(ctx.limits, {"count": 10**6, "skipped": 10**6}))
    return ToolResult.success(fitted, truncated=cut, metadata=metadata)


@tool_handler
def load_skill(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    name = require_str(args, "name")
    if not valid_skill_name(name):
        raise ToolError(
            INVALID_REQUEST,
            "Имя навыка: латинские буквы, цифры, '-', '_' и '.', до 64 символов",
        )
    offset = optional_int(args, "offset", default=0, minimum=0) or 0
    limit = optional_int(args, "limit", minimum=1)

    relative = f"{SKILLS_DIR}/{name}/{SKILL_FILE}"
    resolved = resolve_in_workspace(ctx.workdir, relative)
    if not resolved.absolute.is_file():
        available = [item for item, _ in list_skills(ctx.workdir)[0]][:20]
        hint = f" Доступные навыки: {', '.join(available)}." if available else " Навыков нет."
        raise ToolError(NOT_FOUND, f"Навык не найден: {name}.{hint}")

    read_args: dict[str, Any] = {"path": relative, "offset": offset}
    if limit is not None:
        read_args["limit"] = limit
    return read_file(read_args, ctx)


HANDLERS: dict[str, Handler] = {"load_skill": load_skill}
INTERNAL_HANDLERS: dict[str, Handler] = {"get_skills_index": get_skills_index}

__all__ = [
    "HANDLERS",
    "INTERNAL_HANDLERS",
    "get_skills_index",
    "list_skills",
    "load_skill",
    "parse_description",
    "valid_skill_name",
]
