from __future__ import annotations

import dataclasses
import json
import os

import pytest

from nemo_tools import instructions, registry
from nemo_tools.context import ToolContext
from nemo_tools.instructions import (
    MAX_AGENTS_BYTES,
    get_instructions,
    load_state,
    reset_instructions,
)
from nemo_tools.limits import Limits

CORE_LIMIT = 32 * 1024


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    return root


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    path = tmp_path / "state"
    monkeypatch.setenv("NEMO_STATE_DIR", str(path))
    return path


def make_ctx(workspace, task_id="task-1", **overrides) -> ToolContext:
    limits = dataclasses.replace(Limits(), **overrides)
    return ToolContext(user_id="u1", task_id=task_id, workdir=str(workspace), limits=limits)


def put(root, relative, text):
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="")
    return target


def read(workspace, path, **kwargs):
    return registry.HANDLERS["read_file"]({"path": path}, make_ctx(workspace, **kwargs))


def wire_size(result) -> int:
    payload = {"data": result.to_dict(), "error": None}
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())


# ------------------------------------------------------------------ get_instructions


def test_get_instructions_without_file(workspace):
    result = get_instructions({}, make_ctx(workspace))
    assert result.ok and result.content == ""
    assert result.metadata["sources"] == []
    assert result.metadata["nested"] == []


def test_get_instructions_returns_root_file_and_lists_nested(workspace):
    put(workspace, "AGENTS.md", "Отвечай кратко.\n")
    put(workspace, "a/AGENTS.md", "вложенный")
    put(workspace, "a/b/AGENTS.md", "ещё глубже")
    result = get_instructions({}, make_ctx(workspace))
    assert result.content == "Отвечай кратко."
    assert result.metadata["sources"] == ["AGENTS.md"]
    assert result.metadata["nested"] == ["a/AGENTS.md", "a/b/AGENTS.md"]
    assert "ближайший" in result.metadata["priority"]


@pytest.mark.usefixtures("symlink_support")
def test_get_instructions_ignores_empty_and_hidden_and_linked(workspace, tmp_path):
    put(workspace, "AGENTS.md", "   \n")
    put(workspace, ".git/AGENTS.md", "скрытый")
    put(workspace, "node_modules/x/AGENTS.md", "зависимость")
    outside = tmp_path / "outside"
    put(outside, "AGENTS.md", "чужой")
    (workspace / "link").symlink_to(outside)
    result = get_instructions({}, make_ctx(workspace))
    assert result.content == ""
    assert result.metadata["nested"] == []


@pytest.mark.usefixtures("symlink_support")
def test_get_instructions_ignores_symlinked_root_file_pointing_outside(workspace, tmp_path):
    secret = tmp_path / "secret.md"
    secret.write_text("секрет", encoding="utf-8", newline="")
    (workspace / "AGENTS.md").symlink_to(secret)
    result = get_instructions({}, make_ctx(workspace))
    assert result.content == ""


def test_get_instructions_truncates_big_file(workspace):
    put(workspace, "AGENTS.md", "я" * 10_000)
    result = get_instructions({}, make_ctx(workspace))
    assert result.truncated
    assert "обрезан" in result.content
    assert wire_size(result) <= CORE_LIMIT


def test_get_instructions_limits_nested_listing(workspace):
    for index in range(30):
        put(workspace, f"d{index:02d}/AGENTS.md", "x")
    result = get_instructions({}, make_ctx(workspace))
    assert len(result.metadata["nested"]) == 20
    assert result.metadata["nested_truncated"] is True


# --------------------------------------------------------------- вложенные инструкции


def test_nested_instructions_follow_path_from_general_to_specific(workspace):
    put(workspace, "AGENTS.md", "корень")
    put(workspace, "a/AGENTS.md", "уровень a")
    put(workspace, "a/b/AGENTS.md", "уровень b")
    put(workspace, "a/b/c.txt", "данные")
    result = read(workspace, "a/b/c.txt")
    extra = result.extra_instructions
    assert result.ok and result.content == "данные"
    assert extra.index("уровень a") < extra.index("уровень b")
    assert "корень" not in extra
    assert "a/AGENTS.md" in extra and "a/b/AGENTS.md" in extra


def test_nested_instructions_are_shown_once_per_task(workspace):
    put(workspace, "a/AGENTS.md", "правила a")
    put(workspace, "a/x.txt", "x")
    put(workspace, "a/y.txt", "y")
    assert read(workspace, "a/x.txt").extra_instructions
    assert read(workspace, "a/y.txt").extra_instructions is None
    assert read(workspace, "a/x.txt").extra_instructions is None


def test_nested_instructions_are_shown_again_in_another_task(workspace):
    put(workspace, "a/AGENTS.md", "правила a")
    put(workspace, "a/x.txt", "x")
    handler = registry.HANDLERS["read_file"]
    assert handler({"path": "a/x.txt"}, make_ctx(workspace, "task-1")).extra_instructions
    assert handler({"path": "a/x.txt"}, make_ctx(workspace, "task-2")).extra_instructions


def test_changed_agents_file_is_shown_again(workspace):
    agents = put(workspace, "a/AGENTS.md", "версия 1")
    put(workspace, "a/x.txt", "x")
    assert "версия 1" in read(workspace, "a/x.txt").extra_instructions
    agents.write_text("версия 22", encoding="utf-8", newline="")
    again = read(workspace, "a/x.txt").extra_instructions
    assert again and "версия 22" in again


def test_root_files_get_no_nested_instructions(workspace):
    put(workspace, "AGENTS.md", "корень")
    put(workspace, "top.txt", "x")
    assert read(workspace, "top.txt").extra_instructions is None


def test_failed_call_does_not_mark_instructions_as_shown(workspace):
    put(workspace, "a/AGENTS.md", "правила a")
    missing = read(workspace, "a/missing.txt")
    assert not missing.ok and missing.extra_instructions is None
    assert load_state("task-1") == {}
    put(workspace, "a/x.txt", "x")
    assert read(workspace, "a/x.txt").extra_instructions


def test_write_and_edit_also_carry_nested_instructions(workspace):
    put(workspace, "a/AGENTS.md", "правила a")
    ctx = make_ctx(workspace)
    wrote = registry.HANDLERS["write_file"]({"path": "a/new.txt", "content": "x"}, ctx)
    assert wrote.ok and "правила a" in wrote.extra_instructions
    put(workspace, "b/AGENTS.md", "правила b")
    put(workspace, "b/e.txt", "hello")
    edited = registry.HANDLERS["edit_file"](
        {"path": "b/e.txt", "old_text": "hello", "new_text": "bye"}, ctx
    )
    assert edited.ok and "правила b" in edited.extra_instructions


def test_write_into_a_new_directory_has_no_extra(workspace):
    ctx = make_ctx(workspace)
    wrote = registry.HANDLERS["write_file"]({"path": "fresh/dir/n.txt", "content": "x"}, ctx)
    assert wrote.ok and wrote.extra_instructions is None


def test_other_tools_are_not_wrapped(workspace):
    put(workspace, "a/AGENTS.md", "правила a")
    put(workspace, "a/x.txt", "needle")
    ctx = make_ctx(workspace)
    assert registry.HANDLERS["list_dir"]({"path": "a"}, ctx).extra_instructions is None
    assert registry.HANDLERS["search_text"]({"query": "needle"}, ctx).extra_instructions is None


@pytest.mark.usefixtures("symlink_support")
def test_nested_symlinked_agents_file_outside_workspace_is_ignored(workspace, tmp_path):
    secret = tmp_path / "secret.md"
    secret.write_text("секрет", encoding="utf-8", newline="")
    (workspace / "a").mkdir()
    (workspace / "a/AGENTS.md").symlink_to(secret)
    put(workspace, "a/x.txt", "x")
    result = read(workspace, "a/x.txt")
    assert result.ok and result.extra_instructions is None


def test_nested_instructions_never_break_the_tool(workspace, monkeypatch):
    put(workspace, "a/x.txt", "x")

    def boom(*_args, **_kwargs):
        raise RuntimeError("сбой загрузчика")

    monkeypatch.setattr(instructions, "_nested_extra", boom)
    result = read(workspace, "a/x.txt")
    assert result.ok and result.content == "x" and result.extra_instructions is None


def test_whole_result_with_extra_stays_under_core_limit(workspace):
    nasty = '"\n' * 4000  # 8 КБ, после JSON-экранирования почти вдвое больше
    put(workspace, "a/AGENTS.md", nasty)
    put(workspace, "a/b/AGENTS.md", nasty)
    put(workspace, "a/b/c/AGENTS.md", nasty)
    put(workspace, "a/b/c/big.txt", 'Ёж "кавычки"\n' * 20_000)
    result = read(workspace, "a/b/c/big.txt")
    assert result.ok and result.truncated
    assert result.extra_instructions
    assert wire_size(result) <= CORE_LIMIT


def test_following_pages_of_a_big_file_have_no_extra_and_fit(workspace):
    put(workspace, "a/AGENTS.md", "правила")
    put(workspace, "a/big.txt", "строка данных\n" * 20_000)
    handler = registry.HANDLERS["read_file"]
    ctx = make_ctx(workspace)
    first = handler({"path": "a/big.txt"}, ctx)
    second = handler({"path": "a/big.txt", "offset": first.metadata["next_offset"]}, ctx)
    assert first.extra_instructions and second.extra_instructions is None
    assert wire_size(first) <= CORE_LIMIT and wire_size(second) <= CORE_LIMIT


# ---------------------------------------------------------------------- состояние


def test_state_is_stored_per_task_in_state_dir(workspace, state):
    put(workspace, "a/AGENTS.md", "x")
    put(workspace, "a/x.txt", "x")
    read(workspace, "a/x.txt")
    assert (state / "task-1.json").is_file()
    assert list(load_state("task-1")) == ["a/AGENTS.md"]
    assert load_state("task-2") == {}


def test_weird_task_ids_cannot_escape_state_dir(workspace, state):
    put(workspace, "a/AGENTS.md", "x")
    put(workspace, "a/x.txt", "x")
    handler = registry.HANDLERS["read_file"]
    handler({"path": "a/x.txt"}, make_ctx(workspace, "../../escape"))
    files = [p for p in state.iterdir()]
    assert len(files) == 1 and files[0].name.startswith("h-")
    assert not (state.parent.parent / "escape.json").exists()


def test_corrupt_state_is_treated_as_empty(workspace, state):
    state.mkdir()
    (state / "task-1.json").write_text("{не json", encoding="utf-8", newline="")
    put(workspace, "a/AGENTS.md", "x")
    put(workspace, "a/x.txt", "x")
    assert read(workspace, "a/x.txt").extra_instructions


def test_unwritable_state_dir_does_not_break_tools(workspace, tmp_path, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("файл вместо каталога", encoding="utf-8", newline="")
    monkeypatch.setenv("NEMO_STATE_DIR", str(blocker / "sub"))
    put(workspace, "a/AGENTS.md", "x")
    put(workspace, "a/x.txt", "x")
    first = read(workspace, "a/x.txt")
    second = read(workspace, "a/x.txt")
    assert first.ok and first.extra_instructions
    assert second.ok and second.extra_instructions  # без состояния показываем снова


# -------------------------------------------------------------- reset_instructions


def test_reset_makes_nested_instructions_visible_again(workspace):
    put(workspace, "a/AGENTS.md", "правила")
    put(workspace, "a/x.txt", "x")
    assert read(workspace, "a/x.txt").extra_instructions
    assert read(workspace, "a/x.txt").extra_instructions is None
    result = reset_instructions({}, make_ctx(workspace))
    assert result.ok and result.metadata["reset"] is True
    assert read(workspace, "a/x.txt").extra_instructions


def test_reset_with_explicit_task_id_and_empty_state(workspace):
    ctx = make_ctx(workspace, "task-1")
    assert reset_instructions({"task_id": "other"}, ctx).metadata["reset"] is False
    put(workspace, "a/AGENTS.md", "x")
    put(workspace, "a/x.txt", "x")
    registry.HANDLERS["read_file"]({"path": "a/x.txt"}, make_ctx(workspace, "other"))
    assert reset_instructions({"task_id": "other"}, ctx).metadata["reset"] is True
    assert load_state("other") == {}


# ----------------------------------------------------------------------- registry


def test_registry_public_and_internal_tools():
    assert set(registry.HANDLERS) == {
        "read_file",
        "list_dir",
        "find_files",
        "search_text",
        "write_file",
        "edit_file",
        "load_skill",
    }
    assert set(registry.INTERNAL_HANDLERS) == {
        "get_instructions",
        "reset_instructions",
        "get_skills_index",
    }
    assert not set(registry.HANDLERS) & set(registry.INTERNAL_HANDLERS)


def test_agents_limit_is_eight_kilobytes():
    assert MAX_AGENTS_BYTES == 8 * 1024
    assert os.sep  # модуль подключается без побочных эффектов
