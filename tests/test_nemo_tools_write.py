from __future__ import annotations

import dataclasses
import errno
import os
import stat
import threading

import pytest

from nemo_tools import registry
from nemo_tools.context import ToolContext
from nemo_tools.errors import (
    BINARY_FILE,
    FILE_TOO_LARGE,
    INVALID_PATH,
    INVALID_REQUEST,
    NOT_FOUND,
    PATH_OUTSIDE_WORKSPACE,
    QUOTA_EXCEEDED,
    TOOL_ERROR,
)
from nemo_tools.limits import Limits
from nemo_tools.write_tools import edit_file, write_file


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    return root


def make_ctx(workspace, **overrides) -> ToolContext:
    limits = dataclasses.replace(Limits(), **overrides)
    return ToolContext(user_id="u1", task_id="t1", workdir=str(workspace), limits=limits)


def leftovers(root) -> list[str]:
    return [p.name for p in root.rglob("*") if p.name.startswith(".nemo-")]


# ------------------------------------------------------------------- write_file


def test_write_creates_file_with_nested_dirs(workspace):
    result = write_file({"path": "notes/deep/plan.md", "content": "Привет\n"}, make_ctx(workspace))
    assert result.ok
    assert (workspace / "notes/deep/plan.md").read_text(encoding="utf-8") == "Привет\n"
    assert result.metadata["changed_paths"] == ["notes/deep/plan.md"]
    assert result.metadata["size_bytes"] == len("Привет\n".encode())
    assert result.metadata["created"] is True
    assert leftovers(workspace) == []


def test_write_overwrites_and_keeps_mode(workspace):
    target = workspace / "a.txt"
    target.write_text("old", encoding="utf-8", newline="")
    os.chmod(target, 0o640)
    expected_mode = stat.S_IMODE(target.stat().st_mode)
    result = write_file({"path": "a.txt", "content": "new"}, make_ctx(workspace))
    assert result.ok and result.metadata["created"] is False
    assert target.read_text(encoding="utf-8") == "new"
    assert stat.S_IMODE(target.stat().st_mode) == expected_mode
    assert leftovers(workspace) == []


@pytest.mark.skipif(os.name == "nt", reason="Windows does not implement POSIX mode bits")
def test_write_new_file_has_default_mode(workspace):
    write_file({"path": "a.txt", "content": "x"}, make_ctx(workspace))
    assert stat.S_IMODE((workspace / "a.txt").stat().st_mode) == 0o644


def test_write_empty_content_is_allowed(workspace):
    result = write_file({"path": "empty.txt", "content": ""}, make_ctx(workspace))
    assert result.ok and (workspace / "empty.txt").read_bytes() == b""


def test_write_preserves_newlines_exactly(workspace):
    content = "a\r\nb\nc\r"
    write_file({"path": "n.txt", "content": content}, make_ctx(workspace))
    assert (workspace / "n.txt").read_bytes() == content.encode()


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("../x.txt", PATH_OUTSIDE_WORKSPACE),
        ("/etc/x.txt", PATH_OUTSIDE_WORKSPACE),
        ("a/../../x", PATH_OUTSIDE_WORKSPACE),
        ("", INVALID_PATH),
        (".", INVALID_PATH),
        ("c:/x", INVALID_PATH),
    ],
)
def test_write_rejects_bad_paths(workspace, path, code):
    result = write_file({"path": path, "content": "x"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, code)
    assert list(workspace.iterdir()) == []


def test_write_into_directory_target_fails(workspace):
    (workspace / "d").mkdir()
    result = write_file({"path": "d", "content": "x"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, INVALID_PATH)
    assert leftovers(workspace) == []


def test_write_when_parent_is_a_file_fails(workspace):
    (workspace / "f").write_text("x", encoding="utf-8", newline="")
    result = write_file({"path": "f/inner.txt", "content": "x"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, INVALID_PATH)


@pytest.mark.usefixtures("symlink_support")
def test_write_through_symlink_to_outside_is_blocked(workspace, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (workspace / "link").symlink_to(outside)
    result = write_file({"path": "link/x.txt", "content": "x"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, PATH_OUTSIDE_WORKSPACE)
    assert list(outside.iterdir()) == []


@pytest.mark.usefixtures("symlink_support")
def test_write_through_symlink_inside_replaces_target_keeps_link(workspace):
    (workspace / "real.txt").write_text("old", encoding="utf-8", newline="")
    (workspace / "alias.txt").symlink_to("real.txt")
    result = write_file({"path": "alias.txt", "content": "new"}, make_ctx(workspace))
    assert result.ok
    assert (workspace / "alias.txt").is_symlink()
    assert (workspace / "real.txt").read_text(encoding="utf-8") == "new"


def test_write_too_large_does_not_touch_existing_file(workspace):
    (workspace / "a.txt").write_text("keep", encoding="utf-8", newline="")
    result = write_file(
        {"path": "a.txt", "content": "x" * 11}, make_ctx(workspace, max_file_bytes=10)
    )
    assert (result.ok, result.error_code) == (False, FILE_TOO_LARGE)
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "keep"


def test_write_size_is_counted_in_bytes_not_characters(workspace):
    # 6 символов, 12 байт UTF-8
    result = write_file(
        {"path": "a.txt", "content": "яяяяяя"}, make_ctx(workspace, max_file_bytes=10)
    )
    assert (result.ok, result.error_code) == (False, FILE_TOO_LARGE)


@pytest.mark.parametrize("bad", [None, 5, ["x"], {"a": 1}])
def test_write_requires_string_content(workspace, bad):
    result = write_file({"path": "a.txt", "content": bad}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, INVALID_REQUEST)


def test_write_requires_path(workspace):
    result = write_file({"content": "x"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, INVALID_REQUEST)


def test_write_rejects_unencodable_content(workspace):
    result = write_file({"path": "a.txt", "content": "bad \ud800"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, INVALID_REQUEST)
    assert not (workspace / "a.txt").exists()


def test_write_no_space_keeps_old_file_and_cleans_up(workspace, monkeypatch):
    (workspace / "a.txt").write_text("old", encoding="utf-8", newline="")

    def no_space(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "replace", no_space)
    result = write_file({"path": "a.txt", "content": "new"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, QUOTA_EXCEEDED)
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "old"
    assert leftovers(workspace) == []


def test_write_fsync_failure_keeps_old_file_and_cleans_up(workspace, monkeypatch):
    (workspace / "a.txt").write_text("old", encoding="utf-8", newline="")

    def broken(_fd):
        raise OSError(errno.EDQUOT if hasattr(errno, "EDQUOT") else errno.ENOSPC, "quota")

    monkeypatch.setattr(os, "fsync", broken)
    result = write_file({"path": "a.txt", "content": "new"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, QUOTA_EXCEEDED)
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "old"
    assert leftovers(workspace) == []


def test_write_other_os_error_is_a_tool_error(workspace, monkeypatch):
    def broken(*_args, **_kwargs):
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(os, "replace", broken)
    result = write_file({"path": "a.txt", "content": "x"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, TOOL_ERROR)
    assert leftovers(workspace) == []


def test_concurrent_writes_leave_one_complete_version(workspace):
    ctx = make_ctx(workspace)
    versions = [f"version-{i}-" + "x" * 5000 for i in range(8)]
    errors = []

    def run(text):
        result = write_file({"path": "shared.txt", "content": text}, ctx)
        if not result.ok:
            errors.append(result)

    threads = [threading.Thread(target=run, args=(v,)) for v in versions]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert (workspace / "shared.txt").read_text(encoding="utf-8") in versions
    assert leftovers(workspace) == []


# -------------------------------------------------------------------- edit_file


def test_edit_replaces_single_match(workspace):
    (workspace / "a.txt").write_text("hello world\n", encoding="utf-8", newline="")
    result = edit_file(
        {"path": "a.txt", "old_text": "world", "new_text": "мир"}, make_ctx(workspace)
    )
    assert result.ok
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "hello мир\n"
    assert result.metadata["changed_paths"] == ["a.txt"]
    assert leftovers(workspace) == []


def test_edit_can_delete_text_with_empty_new_text(workspace):
    (workspace / "a.txt").write_text("keep REMOVE keep", encoding="utf-8", newline="")
    result = edit_file(
        {"path": "a.txt", "old_text": " REMOVE", "new_text": ""}, make_ctx(workspace)
    )
    assert result.ok
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "keep keep"


def test_edit_multiline_fragment(workspace):
    (workspace / "a.py").write_text("def f():\n    return 1\n\nprint(f())\n", encoding="utf-8", newline="")
    result = edit_file(
        {"path": "a.py", "old_text": "    return 1\n", "new_text": "    return 2\n"},
        make_ctx(workspace),
    )
    assert result.ok
    assert (workspace / "a.py").read_text(encoding="utf-8") == "def f():\n    return 2\n\nprint(f())\n"


def test_edit_no_match_changes_nothing(workspace):
    (workspace / "a.txt").write_text("abc", encoding="utf-8", newline="")
    result = edit_file(
        {"path": "a.txt", "old_text": "zzz", "new_text": "x"}, make_ctx(workspace)
    )
    assert (result.ok, result.error_code) == (False, TOOL_ERROR)
    assert "не найден" in result.content
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "abc"


def test_edit_ambiguous_match_changes_nothing(workspace):
    (workspace / "a.txt").write_text("a b a b a", encoding="utf-8", newline="")
    result = edit_file(
        {"path": "a.txt", "old_text": "a", "new_text": "X"}, make_ctx(workspace)
    )
    assert (result.ok, result.error_code) == (False, TOOL_ERROR)
    assert "3 раз" in result.content
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "a b a b a"


def test_edit_overlapping_matches_count_as_non_overlapping(workspace):
    (workspace / "a.txt").write_text("aaa", encoding="utf-8", newline="")
    result = edit_file(
        {"path": "a.txt", "old_text": "aa", "new_text": "X"}, make_ctx(workspace)
    )
    # str.count не считает пересечения: одно совпадение, меняется первое
    assert result.ok
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "Xa"


def test_edit_empty_old_text_is_rejected(workspace):
    (workspace / "a.txt").write_text("abc", encoding="utf-8", newline="")
    result = edit_file({"path": "a.txt", "old_text": "", "new_text": "x"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, INVALID_REQUEST)


def test_edit_same_text_is_a_no_op_without_changed_paths(workspace):
    (workspace / "a.txt").write_text("abc", encoding="utf-8", newline="")
    result = edit_file({"path": "a.txt", "old_text": "b", "new_text": "b"}, make_ctx(workspace))
    assert result.ok
    assert result.metadata["changed_paths"] == []


def test_edit_missing_file(workspace):
    result = edit_file({"path": "no.txt", "old_text": "a", "new_text": "b"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, NOT_FOUND)


def test_edit_directory(workspace):
    (workspace / "d").mkdir()
    result = edit_file({"path": "d", "old_text": "a", "new_text": "b"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, INVALID_PATH)


def test_edit_binary_file(workspace):
    (workspace / "b.bin").write_bytes(b"\x00\x01\xff")
    result = edit_file({"path": "b.bin", "old_text": "a", "new_text": "b"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, BINARY_FILE)
    assert (workspace / "b.bin").read_bytes() == b"\x00\x01\xff"


def test_edit_outside_workspace(workspace):
    result = edit_file({"path": "../a", "old_text": "a", "new_text": "b"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, PATH_OUTSIDE_WORKSPACE)


def test_edit_source_file_too_large(workspace):
    (workspace / "a.txt").write_text("x" * 20, encoding="utf-8", newline="")
    result = edit_file(
        {"path": "a.txt", "old_text": "x", "new_text": "y"}, make_ctx(workspace, max_file_bytes=10)
    )
    assert (result.ok, result.error_code) == (False, FILE_TOO_LARGE)


def test_edit_result_too_large_keeps_original(workspace):
    (workspace / "a.txt").write_text("ab", encoding="utf-8", newline="")
    result = edit_file(
        {"path": "a.txt", "old_text": "a", "new_text": "y" * 20},
        make_ctx(workspace, max_file_bytes=10),
    )
    assert (result.ok, result.error_code) == (False, FILE_TOO_LARGE)
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "ab"


def test_edit_hints_about_windows_line_endings(workspace):
    (workspace / "a.txt").write_bytes(b"one\r\ntwo\r\n")
    result = edit_file(
        {"path": "a.txt", "old_text": "one\ntwo", "new_text": "x"}, make_ctx(workspace)
    )
    assert (result.ok, result.error_code) == (False, TOOL_ERROR)
    assert "\\r\\n" in result.content


def test_edit_preserves_mode_and_crlf(workspace):
    target = workspace / "a.txt"
    target.write_bytes(b"one\r\ntwo\r\n")
    os.chmod(target, 0o600)
    expected_mode = stat.S_IMODE(target.stat().st_mode)
    result = edit_file(
        {"path": "a.txt", "old_text": "two", "new_text": "2"}, make_ctx(workspace)
    )
    assert result.ok
    assert target.read_bytes() == b"one\r\n2\r\n"
    assert stat.S_IMODE(target.stat().st_mode) == expected_mode


@pytest.mark.parametrize(
    "args",
    [
        {"path": "a.txt", "new_text": "x"},
        {"path": "a.txt", "old_text": "a"},
        {"path": "a.txt", "old_text": 1, "new_text": "x"},
        {"path": "a.txt", "old_text": "a", "new_text": None},
    ],
)
def test_edit_validates_arguments(workspace, args):
    (workspace / "a.txt").write_text("a", encoding="utf-8", newline="")
    result = edit_file(args, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, INVALID_REQUEST)


def test_edit_no_space_keeps_original(workspace, monkeypatch):
    (workspace / "a.txt").write_text("old", encoding="utf-8", newline="")

    def no_space(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "replace", no_space)
    result = edit_file({"path": "a.txt", "old_text": "old", "new_text": "new"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, QUOTA_EXCEEDED)
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "old"
    assert leftovers(workspace) == []


# --------------------------------------------------------------------- registry


def test_registry_marks_write_tools():
    assert registry.WRITE_TOOLS == {"write_file", "edit_file"}
    assert registry.WRITE_TOOLS <= set(registry.HANDLERS)


def test_write_then_read_roundtrip_through_registry(workspace):
    ctx = make_ctx(workspace)
    registry.HANDLERS["write_file"]({"path": "x/y.txt", "content": "данные"}, ctx)
    result = registry.HANDLERS["read_file"]({"path": "x/y.txt"}, ctx)
    assert result.ok and result.content == "данные"
