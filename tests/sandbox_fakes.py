"""Подмена песочницы участника 3: выполняет runner участника 2 в процессе, без Docker."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from nemo_tools import runner
from runtime.schemas import ExecResult, OperationCheck
from runtime.schemas import ToolResult as RuntimeToolResult


class FakeSandbox:
    def __init__(self, workspace_root: Path, *, healthy: bool = True) -> None:
        self.root = Path(workspace_root)
        self.healthy = healthy
        self.calls: list[dict[str, Any]] = []
        self.shell_calls: list[dict[str, Any]] = []
        self.shell_result = ExecResult(stdout="", stderr="", exit_code=0, duration_ms=5)
        self.raises: BaseException | None = None
        self.checks: list[dict[str, Any]] = []
        self.check_result = OperationCheck(allowed=True)

    async def health(self) -> bool:
        return self.healthy

    async def execute_tool(
        self,
        *,
        user_id: str,
        task_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        timeout_seconds: int | None = None,
        conversation_id: str | None = None,
        traceparent: str | None = None,
    ) -> RuntimeToolResult:
        self.calls.append(
            {
                "user_id": user_id,
                "task_id": task_id,
                "tool": tool_name,
                "arguments": arguments,
                "conversation_id": conversation_id,
                "traceparent": traceparent,
            }
        )
        if self.raises is not None:
            raise self.raises
        workdir = self.root / user_id
        workdir.mkdir(parents=True, exist_ok=True)
        request = {
            "tool": tool_name,
            "arguments": arguments,
            "workdir": str(workdir),
            "user_id": user_id,
            "task_id": task_id,
        }
        result = runner.execute(request, {})
        return RuntimeToolResult(
            ok=result.ok,
            content=result.content,
            error_code=result.error_code,
            truncated=result.truncated,
            extra_instructions=result.extra_instructions,
            metadata=dict(result.metadata),
        )

    async def check_operation(self, *, user_id: str, action: str, **kwargs: Any):
        self.checks.append({"user_id": user_id, "action": action, **kwargs})
        return self.check_result

    async def run_shell(self, *, user_id: str, task_id: str, command: str, **kwargs: Any):
        self.shell_calls.append(
            {"user_id": user_id, "task_id": task_id, "command": command, **kwargs}
        )
        if self.raises is not None:
            raise self.raises
        return self.shell_result

    async def cancel(self, user_id: str) -> bool:
        return False

    async def close(self) -> None:
        return None

    async def cleanup_all(self) -> None:
        return None


class FakeRuntime:
    """Минимум от `RuntimeService`, который нужен склейке."""

    def __init__(self, sandbox: FakeSandbox) -> None:
        self.sandbox = sandbox

    async def execute_tool(self, **kwargs: Any):
        return await self.sandbox.execute_tool(**kwargs)

    async def run_shell(self, **kwargs: Any):
        return await self.sandbox.run_shell(**kwargs)

    async def check_operation(self, **kwargs: Any):
        return await self.sandbox.check_operation(**kwargs)
