from __future__ import annotations

from memory.config import Settings
from runtime.service import RuntimeService


async def test_runtime_service_wires_workspace_and_lease(session_factory, ids, tmp_path):
    settings = Settings(
        workspace_root=str(tmp_path / "workspaces"),
        workspace_quota_bytes=1024,
        lease_ttl_seconds=60,
    )
    service = RuntimeService.create(session_factory, settings)

    info = await service.ensure_user_runtime(ids["user_id"])
    assert info.container_path == "/workspace"
    assert info.file_count == 0

    uploaded = await service.upload_file(
        user_id=ids["user_id"],
        path="AGENTS.md",
        data=b"# rules",
        content_type="text/markdown",
    )
    assert uploaded.size_bytes == 7
    assert await service.read_file(user_id=ids["user_id"], path="AGENTS.md") == b"# rules"
    assert len(await service.list_files(user_id=ids["user_id"])) == 1
    assert await service.delete_file(user_id=ids["user_id"], path="AGENTS.md") is True

    lease = await service.acquire_user_slot(ids["user_id"], ids["task_id"])
    assert lease is not None
    assert await service.release_user_slot(ids["user_id"], ids["task_id"]) is True
