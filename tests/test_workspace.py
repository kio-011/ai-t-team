from __future__ import annotations

import hashlib

import pytest

from runtime.errors import (
    FileTooLarge,
    InvalidPath,
    PathOutsideWorkspace,
    QuotaExceeded,
    RuntimeFailure,
    WorkspaceNotFound,
)
from runtime.workspace import WorkspaceManager
from storage.models import WorkspaceFileRow


@pytest.fixture
def workspace(tmp_path, session_factory) -> WorkspaceManager:
    return WorkspaceManager(
        session_factory,
        tmp_path / "workspaces",
        max_file_bytes=64,
        quota_bytes=100,
        max_read_bytes=32,
    )


async def test_write_read_list_and_metadata(workspace: WorkspaceManager, ids):
    user_id = ids["user_id"]
    file = await workspace.write_text(
        user_id=user_id,
        path="notes/a.txt",
        content="привет",
        content_type="text/plain; charset=utf-8",
    )

    assert file.path == "notes/a.txt"
    assert file.size_bytes == len("привет".encode())
    assert file.sha256 == hashlib.sha256("привет".encode()).hexdigest()
    assert file.content_type == "text/plain; charset=utf-8"
    assert await workspace.read_text(user_id=user_id, path="notes/a.txt") == "привет"

    items = await workspace.list_files(user_id=user_id)
    assert [item.path for item in items] == ["notes/a.txt"]
    assert await workspace.usage_bytes(user_id) == file.size_bytes

    info = await workspace.info(user_id)
    assert info.file_count == 1
    assert info.used_bytes == file.size_bytes
    assert info.container_path == "/workspace"
    assert info.quota_bytes == 100

    stat = await workspace.stat(user_id=user_id, path="notes/a.txt")
    assert stat is not None
    assert stat.id == file.id


async def test_overwrite_updates_one_row(workspace: WorkspaceManager, ids):
    user_id = ids["user_id"]
    first = await workspace.write_text(user_id=user_id, path="a.txt", content="one")
    second = await workspace.write_text(user_id=user_id, path="a.txt", content="two!")

    assert first.id == second.id
    assert second.size_bytes == 4
    assert await workspace.usage_bytes(user_id) == 4
    assert len(await workspace.list_files(user_id=user_id)) == 1
    assert await workspace.read_text(user_id=user_id, path="a.txt") == "two!"


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        ".",
        "../secret",
        "a/../../secret",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
        "\\\\server\\share\\x",
        "a/..",
    ],
)
async def test_path_traversal_is_blocked(workspace: WorkspaceManager, ids, bad_path):
    with pytest.raises(RuntimeFailure):
        workspace.resolve(ids["user_id"], bad_path)


async def test_invalid_absolute_path_is_pathy(workspace: WorkspaceManager, ids):
    with pytest.raises(PathOutsideWorkspace):
        workspace.resolve(ids["user_id"], "/etc/passwd")
    with pytest.raises(InvalidPath):
        workspace.resolve(ids["user_id"], "C:\\Windows\\x")


async def test_users_are_isolated(workspace: WorkspaceManager, ids):
    user_a = ids["user_id"]
    user_b = "00000000-0000-0000-0000-0000000000bb"
    await workspace.write_text(user_id=user_a, path="same.txt", content="A")
    await workspace.write_text(user_id=user_b, path="same.txt", content="B")

    assert await workspace.read_text(user_id=user_a, path="same.txt") == "A"
    assert await workspace.read_text(user_id=user_b, path="same.txt") == "B"
    assert len(await workspace.list_files(user_id=user_a)) == 1
    assert len(await workspace.list_files(user_id=user_b)) == 1

    await workspace.delete(user_id=user_a, path="same.txt")
    assert await workspace.stat(user_id=user_a, path="same.txt") is None
    assert await workspace.stat(user_id=user_b, path="same.txt") is not None


async def test_quota_and_file_size(workspace: WorkspaceManager, ids):
    user_id = ids["user_id"]
    workspace.quota_bytes = 15
    workspace.max_file_bytes = 10

    await workspace.write_text(user_id=user_id, path="a.bin", content="12345678")
    with pytest.raises(QuotaExceeded):
        await workspace.write_text(user_id=user_id, path="b.bin", content="12345678")

    await workspace.write_text(user_id=user_id, path="a.bin", content="12345678")

    with pytest.raises(FileTooLarge):
        await workspace.write_text(user_id=user_id, path="huge.bin", content="x" * 11)


async def test_read_limit_and_not_found(workspace: WorkspaceManager, ids):
    user_id = ids["user_id"]
    await workspace.write_text(user_id=user_id, path="big.txt", content="x" * 40)
    with pytest.raises(FileTooLarge):
        await workspace.read_bytes(user_id=user_id, path="big.txt")
    assert len(await workspace.read_bytes(user_id=user_id, path="big.txt", max_bytes=64)) == 40

    with pytest.raises(WorkspaceNotFound):
        await workspace.read_text(user_id=user_id, path="missing.txt")


async def test_delete_and_cleanup(workspace: WorkspaceManager, ids, tmp_path):
    user_id = ids["user_id"]
    await workspace.write_text(user_id=user_id, path="a.txt", content="a")
    await workspace.write_text(user_id=user_id, path="dir/b.txt", content="b")

    assert await workspace.delete(user_id=user_id, path="a.txt") is True
    assert await workspace.stat(user_id=user_id, path="a.txt") is None
    assert len(await workspace.list_files(user_id=user_id)) == 1

    await workspace.cleanup(user_id=user_id)
    assert await workspace.list_files(user_id=user_id) == []
    assert not (workspace.root / user_id).exists()


async def test_check_operation_uses_disk_and_limits(workspace: WorkspaceManager, ids):
    user_id = ids["user_id"]
    allowed = await workspace.check_operation(
        user_id=user_id, action="write", path="a.txt", size_bytes=10
    )
    assert allowed.allowed is True
    assert allowed.free_bytes == 100

    invalid = await workspace.check_operation(
        user_id=user_id, action="write", path="../x", size_bytes=1
    )
    assert invalid.allowed is False
    assert invalid.error_code == "path_outside_workspace"

    too_large = await workspace.check_operation(
        user_id=user_id, action="write", path="a.txt", size_bytes=65
    )
    assert too_large.allowed is False
    assert too_large.error_code == "file_too_large"

    workspace.max_file_bytes = 128
    await workspace.write_text(user_id=user_id, path="a.txt", content="x" * 95)
    quota = await workspace.check_operation(
        user_id=user_id, action="write", path="b.txt", size_bytes=10
    )
    assert quota.allowed is False
    assert quota.error_code == "quota_exceeded"


async def test_sync_workspace_picks_up_external_files(workspace: WorkspaceManager, ids):
    user_id = ids["user_id"]
    root = workspace.user_root(user_id, create=True)
    target = root / "external.txt"
    target.write_text("hello", encoding="utf-8")

    info = await workspace.sync_workspace(user_id=user_id)
    assert info.file_count == 1
    assert info.used_bytes == 5

    saved = await workspace.stat(user_id=user_id, path="external.txt")
    assert saved is not None
    assert saved.size_bytes == 5
    assert saved.sha256 == hashlib.sha256(b"hello").hexdigest()

    target.write_text("hello world", encoding="utf-8")
    await workspace.sync_workspace(user_id=user_id, paths=["external.txt"])
    saved = await workspace.stat(user_id=user_id, path="external.txt")
    assert saved is not None
    assert saved.size_bytes == 11

    target.unlink()
    await workspace.sync_workspace(user_id=user_id, paths=["external.txt"])
    assert await workspace.stat(user_id=user_id, path="external.txt") is None


async def test_sync_rejects_external_quota_and_file_size(workspace: WorkspaceManager, ids):
    user_id = ids["user_id"]
    root = workspace.user_root(user_id, create=True)

    (root / "big.bin").write_bytes(b"x" * 65)
    with pytest.raises(FileTooLarge):
        await workspace.sync_workspace(user_id=user_id)

    (root / "big.bin").unlink()
    (root / "a.bin").write_bytes(b"x" * 60)
    (root / "b.bin").write_bytes(b"x" * 60)
    with pytest.raises(QuotaExceeded):
        await workspace.sync_workspace(user_id=user_id)


async def test_check_quota_sees_external_file(workspace: WorkspaceManager, ids):
    user_id = ids["user_id"]
    root = workspace.user_root(user_id, create=True)
    (root / "external.bin").write_bytes(b"x" * 95)

    with pytest.raises(QuotaExceeded):
        await workspace.write_text(user_id=user_id, path="new.txt", content="x" * 10)


def test_workspace_files_table_has_no_content_column():
    assert "content" not in WorkspaceFileRow.__table__.columns
    assert "data" not in WorkspaceFileRow.__table__.columns
