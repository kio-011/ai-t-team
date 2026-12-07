from __future__ import annotations

import os

import pytest

from nemo_tools.errors import INVALID_PATH, NOT_FOUND, PATH_OUTSIDE_WORKSPACE, ToolError
from nemo_tools.paths import normalize_relative, resolve_in_workspace


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    return root


def _code(excinfo) -> str:
    return excinfo.value.code


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a.txt", "a.txt"),
        ("dir/sub/a.txt", "dir/sub/a.txt"),
        ("./a.txt", "a.txt"),
        ("dir//a.txt", "dir/a.txt"),
        ("dir\\a.txt", "dir/a.txt"),
        ("  a.txt  ", "a.txt"),
    ],
)
def test_normalize_accepts_safe_paths(raw, expected):
    assert normalize_relative(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", ".", "./", "dir/.."])
def test_normalize_rejects_root_and_empty(raw):
    with pytest.raises(ToolError) as excinfo:
        normalize_relative(raw)
    assert _code(excinfo) in {INVALID_PATH, PATH_OUTSIDE_WORKSPACE}


@pytest.mark.parametrize("raw", ["", ".", "./", "   "])
def test_normalize_allows_root_when_requested(raw):
    assert normalize_relative(raw, allow_root=True) == ""


@pytest.mark.parametrize("raw", ["/etc/passwd", "..", "../a", "a/../b", "a/../../b", "\\..\\a"])
def test_normalize_rejects_escapes(raw):
    with pytest.raises(ToolError) as excinfo:
        normalize_relative(raw)
    assert _code(excinfo) == PATH_OUTSIDE_WORKSPACE


@pytest.mark.parametrize("raw", ["a\x00b", "C:/Windows", "dir/C:x"])
def test_normalize_rejects_invalid_characters(raw):
    with pytest.raises(ToolError) as excinfo:
        normalize_relative(raw)
    assert _code(excinfo) == INVALID_PATH


@pytest.mark.parametrize("raw", [None, 5, b"a", ["a"]])
def test_normalize_rejects_non_strings(raw):
    with pytest.raises(ToolError) as excinfo:
        normalize_relative(raw)
    assert _code(excinfo) == INVALID_PATH


def test_resolve_existing_and_new_files(workspace):
    (workspace / "dir").mkdir()
    (workspace / "dir" / "a.txt").write_text("x", encoding="utf-8", newline="")

    existing = resolve_in_workspace(workspace, "dir/a.txt")
    assert existing.absolute == (workspace / "dir" / "a.txt").resolve()
    assert existing.relative == "dir/a.txt"

    new = resolve_in_workspace(workspace, "dir/new/b.txt")
    assert new.absolute == (workspace / "dir" / "new" / "b.txt").resolve()


def test_resolve_root_only_when_allowed(workspace):
    root = resolve_in_workspace(workspace, ".", allow_root=True)
    assert root.absolute == workspace.resolve()
    assert root.relative == ""
    with pytest.raises(ToolError) as excinfo:
        resolve_in_workspace(workspace, ".")
    assert _code(excinfo) == INVALID_PATH


def test_resolve_missing_workspace(tmp_path):
    with pytest.raises(ToolError) as excinfo:
        resolve_in_workspace(tmp_path / "nope", "a.txt")
    assert _code(excinfo) == NOT_FOUND


def test_resolve_workspace_must_be_directory(tmp_path):
    file_path = tmp_path / "file"
    file_path.write_text("x", encoding="utf-8", newline="")
    with pytest.raises(ToolError) as excinfo:
        resolve_in_workspace(file_path, "a.txt")
    assert _code(excinfo) == NOT_FOUND


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="нет символических ссылок")
class TestSymlinks:
    @pytest.mark.usefixtures("symlink_support")
    def test_link_to_outside_file_is_blocked(self, workspace, tmp_path):
        secret = tmp_path / "secret.txt"
        secret.write_text("secret", encoding="utf-8", newline="")
        (workspace / "AGENTS.md").symlink_to(secret)
        with pytest.raises(ToolError) as excinfo:
            resolve_in_workspace(workspace, "AGENTS.md")
        assert _code(excinfo) == PATH_OUTSIDE_WORKSPACE

    @pytest.mark.usefixtures("symlink_support")
    def test_link_to_outside_directory_is_blocked_for_new_file(self, workspace, tmp_path):
        outside = tmp_path / "outside"
        outside.mkdir()
        (workspace / "out").symlink_to(outside, target_is_directory=True)
        with pytest.raises(ToolError) as excinfo:
            resolve_in_workspace(workspace, "out/new.txt")
        assert _code(excinfo) == PATH_OUTSIDE_WORKSPACE

    @pytest.mark.usefixtures("symlink_support")
    def test_link_inside_workspace_is_allowed(self, workspace):
        (workspace / "real").mkdir()
        (workspace / "real" / "a.txt").write_text("x", encoding="utf-8", newline="")
        (workspace / "alias").symlink_to(workspace / "real", target_is_directory=True)
        resolved = resolve_in_workspace(workspace, "alias/a.txt")
        assert resolved.absolute == (workspace / "real" / "a.txt").resolve()

    @pytest.mark.usefixtures("symlink_support")
    def test_sibling_directory_with_same_prefix_is_blocked(self, tmp_path):
        root = tmp_path / "ws"
        sibling = tmp_path / "ws2"
        root.mkdir()
        sibling.mkdir()
        (root / "link").symlink_to(sibling, target_is_directory=True)
        with pytest.raises(ToolError) as excinfo:
            resolve_in_workspace(root, "link/a.txt")
        assert _code(excinfo) == PATH_OUTSIDE_WORKSPACE

    @pytest.mark.usefixtures("symlink_support")
    def test_link_to_root_is_not_a_file(self, workspace):
        (workspace / "self").symlink_to(workspace, target_is_directory=True)
        with pytest.raises(ToolError) as excinfo:
            resolve_in_workspace(workspace, "self")
        assert _code(excinfo) == INVALID_PATH

    @pytest.mark.usefixtures("symlink_support")
    def test_symlink_loop_never_escapes_workspace(self, workspace):
        # Python 3.11-3.12 бросают RuntimeError на петле, Python 3.13 молча возвращает
        # путь. В обоих случаях наружу путь не выходит; ошибку открытия файла
        # (ELOOP) обрабатывают сами инструменты.
        (workspace / "a").symlink_to(workspace / "b")
        (workspace / "b").symlink_to(workspace / "a")
        try:
            resolved = resolve_in_workspace(workspace, "a")
        except ToolError as error:
            assert error.code == INVALID_PATH
        else:
            assert resolved.absolute.is_relative_to(workspace.resolve())
