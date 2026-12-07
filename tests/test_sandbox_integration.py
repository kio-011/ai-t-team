from __future__ import annotations

import os

import docker
import pytest
from docker.errors import DockerException, ImageNotFound

from runtime.sandbox import DockerSandbox
from runtime.workspace import WorkspaceManager

pytestmark = pytest.mark.skipif(
    os.getenv("NEMO_TEST_DOCKER") != "1",
    reason="NEMO_TEST_DOCKER is not set",
)


async def test_docker_sandbox_executes_and_persists_workspace(
    tmp_path, session_factory, ids
):
    image = os.getenv("NEMO_TEST_SANDBOX_IMAGE", "python:3.12-slim")
    try:
        client = docker.from_env()
        client.images.get(image)
    except (DockerException, ImageNotFound):
        pytest.skip(f"image {image} is not available")

    workspace = WorkspaceManager(session_factory, tmp_path / "workspaces")
    sandbox = DockerSandbox(
        workspace,
        image=image,
        default_timeout_seconds=5,
        max_output_bytes=64,
    )
    assert await sandbox.health() is True

    try:
        result = await sandbox.execute(
            user_id=ids["user_id"],
            task_id=ids["task_id"],
            command="echo hello",
        )
        assert result.exit_code == 0
        assert result.stdout.strip() == "hello"
        assert result.timed_out is False

        result = await sandbox.execute(
            user_id=ids["user_id"],
            task_id=ids["task_id"],
            command="printf 'persisted' > /workspace/out.txt",
        )
        assert result.exit_code == 0
        assert await workspace.read_text(user_id=ids["user_id"], path="out.txt") == "persisted"
        saved = await workspace.stat(user_id=ids["user_id"], path="out.txt")
        assert saved is not None
        assert saved.size_bytes == 9

        timed = await sandbox.execute(
            user_id=ids["user_id"],
            task_id=ids["task_id"],
            command="sleep 30",
            timeout_seconds=1,
        )
        assert timed.timed_out is True
        assert timed.exit_code == 124

        again = await sandbox.execute(
            user_id=ids["user_id"],
            task_id=ids["task_id"],
            command="echo again",
        )
        assert again.stdout.strip() == "again"
    finally:
        await sandbox.cancel(ids["user_id"])
        await sandbox.close()
        client.close()
