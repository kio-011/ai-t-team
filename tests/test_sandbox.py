from __future__ import annotations

import pytest

from runtime.errors import PathOutsideWorkspace, RuntimeFailure
from runtime.sandbox import DockerSandbox
from runtime.schemas import ExecResult
from runtime.workspace import WorkspaceManager


@pytest.fixture
def sandbox(tmp_path, session_factory) -> DockerSandbox:
    workspace = WorkspaceManager(session_factory, tmp_path / "workspaces")
    return DockerSandbox(workspace, image="unused")


def test_container_cwd_is_validated(sandbox: DockerSandbox, ids):
    user = ids["user_id"]
    assert sandbox._container_cwd(user, None) == "/workspace"
    assert sandbox._container_cwd(user, ".") == "/workspace"
    assert sandbox._container_cwd(user, "notes") == "/workspace/notes"
    assert sandbox._container_cwd(user, "/workspace/notes") == "/workspace/notes"

    with pytest.raises(RuntimeFailure):
        sandbox._container_cwd(user, "../outside")
    with pytest.raises(PathOutsideWorkspace):
        sandbox._container_cwd(user, "/etc/passwd")


class _FakeSandbox(DockerSandbox):
    def __init__(self, workspace, result: ExecResult) -> None:
        super().__init__(workspace, image="unused")
        self.result = result
        self.calls: list[dict] = []

    async def execute(self, **kwargs) -> ExecResult:  # type: ignore[override]
        self.calls.append(kwargs)
        return self.result


async def test_execute_tool_parses_runner_json(tmp_path, session_factory, ids):
    workspace = WorkspaceManager(session_factory, tmp_path / "workspaces")
    sandbox = _FakeSandbox(
        workspace,
        ExecResult(
            stdout='{"ok": true, "content": "file written", "truncated": false}',
            stderr="",
            exit_code=0,
            duration_ms=10,
        ),
    )
    result = await sandbox.execute_tool(
        user_id=ids["user_id"],
        task_id=ids["task_id"],
        tool_name="write_file",
        arguments={"path": "a.txt", "content": "hi"},
    )
    assert result.ok is True
    assert result.content == "file written"
    assert sandbox.calls[0]["command"] == ["python", "-m", "nemo_tools.runner"]
    assert "NEMO_TOOL_REQUEST" in sandbox.calls[0]["environment"]


async def test_execute_tool_rejects_bad_output(tmp_path, session_factory, ids):
    workspace = WorkspaceManager(session_factory, tmp_path / "workspaces")
    sandbox = _FakeSandbox(
        workspace,
        ExecResult(stdout="not json", stderr="boom", exit_code=1, duration_ms=5),
    )
    result = await sandbox.execute_tool(
        user_id=ids["user_id"],
        task_id=ids["task_id"],
        tool_name="read_file",
        arguments={"path": "a.txt"},
    )
    assert result.ok is False
    assert result.error_code == "tool_error"
    assert "boom" in result.content


async def test_execute_tool_timeout(tmp_path, session_factory, ids):
    workspace = WorkspaceManager(session_factory, tmp_path / "workspaces")
    sandbox = _FakeSandbox(
        workspace,
        ExecResult(stdout="", stderr="timeout", exit_code=124, duration_ms=1000, timed_out=True),
    )
    result = await sandbox.execute_tool(
        user_id=ids["user_id"],
        task_id=ids["task_id"],
        tool_name="run_shell",
        arguments={"command": "sleep 10"},
        timeout_seconds=1,
    )
    assert result.ok is False
    assert result.error_code == "timeout"
