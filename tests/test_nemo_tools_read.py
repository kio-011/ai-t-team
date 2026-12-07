from __future__ import annotations

import dataclasses
import json
import os

import pytest

from nemo_tools.context import ToolContext
from nemo_tools.errors import (
    BINARY_FILE,
    INVALID_PATH,
    INVALID_REQUEST,
    NOT_FOUND,
    PATH_OUTSIDE_WORKSPACE,
)
from nemo_tools.limits import Limits
from nemo_tools.read_tools import (
    HANDLERS,
    MORE_HINT_PREFIX,
    find_files,
    list_dir,
    read_file,
    search_text,
)

CORE_LIMIT = 32 * 1024  # потолок ядра участника 1 на весь результат


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    return root


def make_ctx(workspace, **overrides) -> ToolContext:
    limits = dataclasses.replace(Limits(), **overrides)
    return ToolContext(user_id="u1", task_id="t1", workdir=str(workspace), limits=limits)


def wrapped_size(result) -> int:
    """Размер результата так, как его посчитает ядро: обёртка data/error."""
    payload = {"data": result.to_dict(), "error": None}
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def read_all(ctx, path: str) -> str:
    """Читает файл порциями по next_offset, как это делает модель."""
    offset, parts = 0, []
    for _ in range(500):
        result = read_file({"path": path, "offset": offset}, ctx)
        assert result.ok, result.content
        assert wrapped_size(result) <= CORE_LIMIT
        if result.truncated:
            cut = result.content.rindex(MORE_HINT_PREFIX)
            parts.append(result.content[:cut])
            assert result.metadata["next_offset"] > offset
            offset = result.metadata["next_offset"]
        else:
            parts.append(result.content)
            assert "next_offset" not in result.metadata
            return "".join(parts)
    raise AssertionError("чтение не закончилось")


# --------------------------------------------------------------------- read_file


def test_read_small_file(workspace):
    (workspace / "a.txt").write_text("привет\nмир\n", encoding="utf-8", newline="")
    result = read_file({"path": "a.txt"}, make_ctx(workspace))
    assert result.ok
    assert result.content == "привет\nмир\n"
    assert result.truncated is False
    assert result.metadata["size_bytes"] == len("привет\nмир\n".encode())
    assert "next_offset" not in result.metadata


def test_read_empty_file(workspace):
    (workspace / "empty.txt").write_text("", encoding="utf-8", newline="")
    result = read_file({"path": "empty.txt"}, make_ctx(workspace))
    assert result.ok
    assert result.content == "[файл пуст]"


def test_read_in_chunks_reconstructs_cyrillic_file(workspace):
    original = "".join(f"строка номер {i} с кириллицей\n" for i in range(6000))
    (workspace / "big.txt").write_text(original, encoding="utf-8", newline="")
    assert len(original.encode()) > 150_000
    assert read_all(make_ctx(workspace), "big.txt") == original


def test_read_in_chunks_with_worst_case_escaping(workspace):
    original = '"\n' * 40_000  # каждая кавычка и перевод строки удваиваются в JSON
    (workspace / "quotes.txt").write_text(original, encoding="utf-8", newline="")
    assert read_all(make_ctx(workspace), "quotes.txt") == original


def test_chunk_boundaries_never_split_multibyte_characters(workspace):
    original = "ё" * 40_000
    (workspace / "yo.txt").write_text(original, encoding="utf-8", newline="")
    assert read_all(make_ctx(workspace), "yo.txt") == original


def test_first_chunk_reports_truncation_and_next_offset(workspace):
    (workspace / "big.txt").write_text("a" * 100_000, encoding="utf-8", newline="")
    result = read_file({"path": "big.txt"}, make_ctx(workspace))
    assert result.truncated is True
    next_offset = result.metadata["next_offset"]
    assert 0 < next_offset < 100_000
    assert result.metadata["bytes_returned"] == next_offset
    assert f"offset={next_offset}" in result.content
    assert wrapped_size(result) <= CORE_LIMIT


def test_limit_controls_chunk_size(workspace):
    (workspace / "a.txt").write_text("0123456789" * 10, encoding="utf-8", newline="")
    result = read_file({"path": "a.txt", "limit": 10}, make_ctx(workspace))
    assert result.content.startswith("0123456789")
    assert result.truncated is True
    assert result.metadata["next_offset"] == 10


def test_offset_continues_from_given_byte(workspace):
    (workspace / "a.txt").write_text("0123456789", encoding="utf-8", newline="")
    result = read_file({"path": "a.txt", "offset": 4}, make_ctx(workspace))
    assert result.content == "456789"
    assert result.metadata["offset"] == 4


def test_max_read_bytes_caps_one_call(workspace):
    (workspace / "a.txt").write_text("x" * 1000, encoding="utf-8", newline="")
    result = read_file({"path": "a.txt"}, make_ctx(workspace, max_read_bytes=100))
    assert result.metadata["bytes_returned"] == 100
    assert result.metadata["next_offset"] == 100


def test_offset_inside_multibyte_character_is_aligned(workspace):
    (workspace / "yo.txt").write_text("ё" * 10, encoding="utf-8", newline="")
    result = read_file({"path": "yo.txt", "offset": 1}, make_ctx(workspace))
    assert result.ok
    assert result.content == "ё" * 9
    assert result.metadata["offset"] == 2


def test_offset_past_end(workspace):
    (workspace / "a.txt").write_text("abc", encoding="utf-8", newline="")
    result = read_file({"path": "a.txt", "offset": 50}, make_ctx(workspace))
    assert result.ok
    assert "за концом файла" in result.content
    assert result.truncated is False


def test_limit_too_small_for_one_character(workspace):
    (workspace / "yo.txt").write_text("ё" * 10, encoding="utf-8", newline="")
    result = read_file({"path": "yo.txt", "limit": 1}, make_ctx(workspace))
    assert result.ok is False
    assert result.error_code == INVALID_REQUEST


@pytest.mark.parametrize("args", [{"path": "a.txt", "offset": -1}, {"path": "a.txt", "limit": 0}])
def test_invalid_numeric_arguments(workspace, args):
    (workspace / "a.txt").write_text("abc", encoding="utf-8", newline="")
    result = read_file(args, make_ctx(workspace))
    assert result.ok is False
    assert result.error_code == INVALID_REQUEST


@pytest.mark.parametrize(
    "args",
    [{}, {"path": 5}, {"path": "a.txt", "offset": "1"}, {"path": "a.txt", "offset": True}],
)
def test_invalid_argument_types(workspace, args):
    result = read_file(args, make_ctx(workspace))
    assert result.ok is False
    assert result.error_code == INVALID_REQUEST


def test_read_missing_file(workspace):
    result = read_file({"path": "nope.txt"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, NOT_FOUND)


def test_read_directory_is_an_error(workspace):
    (workspace / "dir").mkdir()
    result = read_file({"path": "dir"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, INVALID_PATH)


def test_read_binary_file(workspace):
    (workspace / "bin.dat").write_bytes(b"abc\x00def")
    result = read_file({"path": "bin.dat"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, BINARY_FILE)


@pytest.mark.parametrize("payload", [b"abc\xff\xfe", b"abc\xd1", b"\xd1"])
def test_read_non_utf8_never_loops(workspace, payload):
    (workspace / "bad.txt").write_bytes(payload)
    result = read_file({"path": "bad.txt"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, BINARY_FILE)


def test_read_outside_workspace_is_blocked(workspace):
    result = read_file({"path": "../secret"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, PATH_OUTSIDE_WORKSPACE)


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="нет символических ссылок")
@pytest.mark.usefixtures("symlink_support")
def test_read_through_symlink_to_outside_is_blocked(workspace, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("secret", encoding="utf-8", newline="")
    (workspace / "AGENTS.md").symlink_to(secret)
    result = read_file({"path": "AGENTS.md"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, PATH_OUTSIDE_WORKSPACE)


# ---------------------------------------------------------------------- list_dir


def build_tree(root):
    (root / "src" / "pkg").mkdir(parents=True)
    (root / "src" / "main.py").write_text("print(1)", encoding="utf-8", newline="")
    (root / "src" / "pkg" / "mod.py").write_text("x = 1", encoding="utf-8", newline="")
    (root / "README.md").write_text("# hi", encoding="utf-8", newline="")
    (root / "docs").mkdir()


def test_list_dir_default_depth_one(workspace):
    build_tree(workspace)
    result = list_dir({}, make_ctx(workspace))
    lines = result.content.splitlines()
    assert lines == ["docs/", "src/", "README.md  (4 Б)"]
    assert result.truncated is False


def test_list_dir_depth_two_shows_children_indented(workspace):
    build_tree(workspace)
    result = list_dir({"depth": 2}, make_ctx(workspace))
    lines = result.content.splitlines()
    assert "src/" in lines
    assert "  pkg/" in lines
    assert "  main.py  (8 Б)" in lines
    assert not any("mod.py" in line for line in lines)


def test_list_dir_depth_is_capped(workspace):
    build_tree(workspace)
    result = list_dir({"depth": 99}, make_ctx(workspace, list_max_depth=2))
    assert result.metadata["depth"] == 2


def test_list_dir_subdirectory(workspace):
    build_tree(workspace)
    result = list_dir({"path": "src"}, make_ctx(workspace))
    assert result.content.splitlines() == ["pkg/", "main.py  (8 Б)"]


def test_list_dir_entry_limit_truncates(workspace):
    for index in range(30):
        (workspace / f"f{index:02d}.txt").write_text("x", encoding="utf-8", newline="")
    result = list_dir({}, make_ctx(workspace, list_max_entries=10))
    assert result.truncated is True
    assert result.metadata["entries"] == 10
    assert "показаны первые 10 записей" in result.content


def test_list_dir_empty_directory(workspace):
    result = list_dir({}, make_ctx(workspace))
    assert result.content == "[каталог пуст]"


def test_list_dir_on_file_is_an_error(workspace):
    (workspace / "a.txt").write_text("x", encoding="utf-8", newline="")
    result = list_dir({"path": "a.txt"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, INVALID_PATH)


def test_list_dir_missing(workspace):
    result = list_dir({"path": "nope"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, NOT_FOUND)


def test_list_dir_output_fits_core_limit(workspace):
    for index in range(150):
        (workspace / ("длинное_имя_файла_" * 4 + f"{index}.txt")).write_text("x", encoding="utf-8", newline="")
    result = list_dir({}, make_ctx(workspace, list_max_entries=500))
    assert wrapped_size(result) <= CORE_LIMIT


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="нет символических ссылок")
@pytest.mark.usefixtures("symlink_support")
def test_list_dir_does_not_descend_into_symlinked_directory(workspace, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("s", encoding="utf-8", newline="")
    (workspace / "out").symlink_to(outside, target_is_directory=True)
    result = list_dir({"depth": 3}, make_ctx(workspace))
    assert "out -> [символическая ссылка]" in result.content
    assert "secret.txt" not in result.content


# -------------------------------------------------------------------- find_files


def test_find_files_by_name_at_any_depth(workspace):
    build_tree(workspace)
    result = find_files({"pattern": "*.py"}, make_ctx(workspace))
    assert result.content.splitlines() == ["src/main.py", "src/pkg/mod.py"]


def test_find_files_with_path_pattern(workspace):
    build_tree(workspace)
    result = find_files({"pattern": "pkg/*.py", "path": "src"}, make_ctx(workspace))
    assert result.content.splitlines() == ["src/pkg/mod.py"]


def test_find_files_in_subdirectory_returns_workspace_paths(workspace):
    build_tree(workspace)
    result = find_files({"pattern": "*.py", "path": "src/pkg"}, make_ctx(workspace))
    assert result.content.splitlines() == ["src/pkg/mod.py"]


def test_find_files_nothing_found(workspace):
    build_tree(workspace)
    result = find_files({"pattern": "*.rs"}, make_ctx(workspace))
    assert result.ok
    assert result.content == "[ничего не найдено]"


def test_find_files_is_case_sensitive(workspace):
    (workspace / "A.TXT").write_text("x", encoding="utf-8", newline="")
    result = find_files({"pattern": "*.txt"}, make_ctx(workspace))
    assert result.content == "[ничего не найдено]"


def test_find_files_result_limit(workspace):
    for index in range(30):
        (workspace / f"f{index:02d}.txt").write_text("x", encoding="utf-8", newline="")
    result = find_files({"pattern": "*.txt"}, make_ctx(workspace, list_max_entries=5))
    assert result.truncated is True
    assert result.content.splitlines()[:5] == [f"f{index:02d}.txt" for index in range(5)]
    assert "показаны первые результаты" in result.content


def test_find_files_scan_limit(workspace):
    for index in range(50):
        (workspace / f"f{index:02d}.txt").write_text("x", encoding="utf-8", newline="")
    result = find_files({"pattern": "zzz*"}, make_ctx(workspace, scan_max_entries=10))
    assert result.truncated is True
    assert "поиск прерван" in result.content


def test_find_files_rejects_empty_pattern(workspace):
    result = find_files({"pattern": "  "}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, INVALID_REQUEST)


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="нет символических ссылок")
@pytest.mark.usefixtures("symlink_support")
def test_find_files_does_not_follow_symlinked_directories(workspace, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("s", encoding="utf-8", newline="")
    (workspace / "out").symlink_to(outside, target_is_directory=True)
    result = find_files({"pattern": "*.py"}, make_ctx(workspace))
    assert "secret.py" not in result.content


# ------------------------------------------------------------------- search_text


def test_search_text_finds_lines_with_numbers(workspace):
    (workspace / "a.txt").write_text("один\nдва нужное слово\nтри\n", encoding="utf-8", newline="")
    (workspace / "b.txt").write_text("ничего\n", encoding="utf-8", newline="")
    result = search_text({"query": "нужное"}, make_ctx(workspace))
    assert result.content == "a.txt:2: два нужное слово"
    assert result.metadata["matches"] == 1


def test_search_text_ignore_case(workspace):
    (workspace / "a.txt").write_text("Hello World\n", encoding="utf-8", newline="")
    plain = search_text({"query": "hello"}, make_ctx(workspace))
    folded = search_text({"query": "hello", "ignore_case": True}, make_ctx(workspace))
    assert plain.content == "[ничего не найдено]"
    assert folded.content == "a.txt:1: Hello World"


def test_search_text_in_single_file_and_subdirectory(workspace):
    build_tree(workspace)
    (workspace / "src" / "main.py").write_text("needle here\n", encoding="utf-8", newline="")
    (workspace / "README.md").write_text("needle too\n", encoding="utf-8", newline="")
    one_file = search_text({"query": "needle", "path": "README.md"}, make_ctx(workspace))
    assert one_file.content == "README.md:1: needle too"
    in_dir = search_text({"query": "needle", "path": "src"}, make_ctx(workspace))
    assert in_dir.content == "src/main.py:1: needle here"


def test_search_text_skips_binary_and_large_files(workspace):
    (workspace / "bin.dat").write_bytes(b"needle\x00binary")
    (workspace / "huge.txt").write_text("needle " * 100, encoding="utf-8", newline="")
    (workspace / "ok.txt").write_text("needle\n", encoding="utf-8", newline="")
    result = search_text({"query": "needle"}, make_ctx(workspace, max_read_bytes=100))
    assert "ok.txt:1: needle" in result.content
    assert "бинарных файлов пропущено: 1" in result.content
    assert "слишком больших файлов пропущено: 1" in result.content


def test_search_text_match_limit(workspace):
    (workspace / "a.txt").write_text("needle\n" * 100, encoding="utf-8", newline="")
    result = search_text({"query": "needle"}, make_ctx(workspace, search_max_matches=5))
    assert result.truncated is True
    assert result.metadata["matches"] == 5
    assert "показаны первые 5 совпадений" in result.content


def test_search_text_shortens_long_lines(workspace):
    (workspace / "a.txt").write_text("needle" + "x" * 1000 + "\n", encoding="utf-8", newline="")
    result = search_text({"query": "needle"}, make_ctx(workspace))
    assert result.content.splitlines()[0].endswith("…")
    assert len(result.content) < 400


def test_search_text_tolerates_invalid_utf8(workspace):
    (workspace / "a.txt").write_bytes(b"needle \xff\xfe tail\n")
    result = search_text({"query": "needle"}, make_ctx(workspace))
    assert result.ok
    assert "a.txt:1: needle" in result.content


def test_search_text_rejects_empty_query(workspace):
    result = search_text({"query": ""}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, INVALID_REQUEST)


def test_search_text_output_fits_core_limit(workspace):
    (workspace / "a.txt").write_text(("needle " + "я" * 250 + "\n") * 200, encoding="utf-8", newline="")
    result = search_text({"query": "needle"}, make_ctx(workspace, search_max_matches=200))
    assert wrapped_size(result) <= CORE_LIMIT


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="нет символических ссылок")
@pytest.mark.usefixtures("symlink_support")
def test_search_text_ignores_symlinked_files(workspace, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("needle secret\n", encoding="utf-8", newline="")
    (workspace / "link.txt").symlink_to(secret)
    result = search_text({"query": "needle"}, make_ctx(workspace))
    assert result.content == "[ничего не найдено]"


def test_search_text_outside_workspace_is_blocked(workspace):
    result = search_text({"query": "x", "path": "../.."}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, PATH_OUTSIDE_WORKSPACE)


def test_handlers_registry_lists_all_read_tools():
    assert set(HANDLERS) == {"read_file", "list_dir", "find_files", "search_text"}
