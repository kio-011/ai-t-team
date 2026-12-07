from __future__ import annotations

import pytest

from runtime.errors import PathOutsideWorkspace, RuntimeFailure, ToolExecutionError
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


class _WritingSandbox(DockerSandbox):
    async def execute(self, **kwargs) -> ExecResult:  # type: ignore[override]
        user_id = kwargs["user_id"]
        root = self.workspace.user_root(user_id, create=True)
        (root / "a.txt").write_text("hi", encoding="utf-8")
        return ExecResult(
            stdout=(
                '{"ok": true, "content": "written", '
                '"metadata": {"changed_paths": ["a.txt"]}}'
            ),
            stderr="",
            exit_code=0,
            duration_ms=1,
        )


@pytest.mark.parametrize(("shell", "prefix"), [
    ("bash", ["/bin/bash", "--noprofile", "--norc", "-c"]),
    ("powershell", ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command"]),
])
async def test_shell_commands_are_passed_verbatim_to_selected_interpreter(session_factory, tmp_path, ids, shell, prefix):
    workspace = WorkspaceManager(session_factory, tmp_path)
    sandbox = _FakeSandbox(workspace, ExecResult(stdout="", stderr="", exit_code=0, duration_ms=1))
    command = "Write-Output '$HOME'; exit 0"
    await sandbox.run_shell(user_id=ids["user_id"], task_id=ids["task_id"], command=command, shell=shell)
    assert sandbox.calls[0]["command"] == [*prefix, command]


async def test_unknown_shell_is_rejected_before_container_access(sandbox, ids):
    with pytest.raises(ToolExecutionError):
        await sandbox.run_shell(user_id=ids["user_id"], task_id=ids["task_id"], command="hello", shell="unknown")


async def test_rebuilt_sandbox_replaces_old_container_without_removing_workspace(sandbox, ids):
    from unittest.mock import Mock

    root = sandbox.workspace.user_root(ids["user_id"], create=True)
    (root / "keep.txt").write_text("preserved", encoding="utf-8")
    client = Mock()
    client.images.get.return_value.id = "new-image"
    old = client.containers.get.return_value
    old.image.id = "old-image"
    sandbox._client = client
    await sandbox.ensure_container(ids["user_id"])
    old.remove.assert_called_once_with(force=True)
    client.containers.run.assert_called_once()
    assert (root / "keep.txt").read_text(encoding="utf-8") == "preserved"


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


async def test_execute_tool_syncs_changed_paths(tmp_path, session_factory, ids):
    workspace = WorkspaceManager(session_factory, tmp_path / "workspaces")
    sandbox = _WritingSandbox(workspace, image="unused")
    result = await sandbox.execute_tool(
        user_id=ids["user_id"],
        task_id=ids["task_id"],
        tool_name="write_file",
        arguments={"path": "a.txt", "content": "hi"},
        conversation_id=ids["conversation_id"],
        traceparent="00-" + "a" * 32 + "-" + "b" * 16 + "-01",
    )
    assert result.ok is True
    saved = await workspace.stat(user_id=ids["user_id"], path="a.txt")
    assert saved is not None
    assert saved.size_bytes == 2
    assert result.metadata["workspace"]["used_bytes"] == 2
