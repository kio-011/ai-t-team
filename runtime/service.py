"""Фасад runtime-слоя: workspace + lease + sandbox."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from memory.config import Settings, get_settings
from runtime.leases import LeaseManager
from runtime.sandbox import DockerSandbox
from runtime.schemas import (
    ExecResult,
    OperationCheck,
    ToolResult,
    UserLease,
    WorkspaceFile,
    WorkspaceInfo,
)
from runtime.workspace import WorkspaceManager


@dataclass
class RuntimeService:
    settings: Settings
    session_factory: async_sessionmaker[AsyncSession]
    workspace: WorkspaceManager
    leases: LeaseManager
    sandbox: DockerSandbox

    @classmethod
    def create(
        cls,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings | None = None,
        *,
        sandbox: DockerSandbox | None = None,
    ) -> RuntimeService:
        settings = settings or get_settings()
        workspace = WorkspaceManager(
            session_factory,
            settings.workspace_root,
            container_path=settings.workspace_container_path,
            max_file_bytes=settings.workspace_max_file_bytes,
            quota_bytes=settings.workspace_quota_bytes,
            max_read_bytes=settings.workspace_max_read_bytes,
        )
        leases = LeaseManager(
            session_factory,
            default_ttl_seconds=settings.lease_ttl_seconds,
        )
        sandbox = sandbox or DockerSandbox(
            workspace,
            image=settings.sandbox_image,
            container_prefix=settings.sandbox_container_prefix,
            cpu_count=settings.sandbox_cpu_count,
            memory_mb=settings.sandbox_memory_mb,
            pids_limit=settings.sandbox_pids_limit,
            default_timeout_seconds=settings.sandbox_timeout_seconds,
            max_output_bytes=settings.sandbox_max_output_bytes,
            network_enabled=settings.sandbox_network_enabled,
            runner_command=settings.sandbox_runner_command,
            user=settings.sandbox_user or None,
        )
        return cls(
            settings=settings,
            session_factory=session_factory,
            workspace=workspace,
            leases=leases,
            sandbox=sandbox,
        )

    async def ensure_user_runtime(self, user_id: str) -> WorkspaceInfo:
        return await self.workspace.ensure_workspace(user_id)

    async def upload_file(
        self,
        *,
        user_id: str,
        path: str,
        data: bytes,
        content_type: str | None = None,
    ) -> WorkspaceFile:
        """Загрузка файла от П4: файл на диск, метаданные в БД."""
        return await self.workspace.write_bytes(
            user_id=user_id,
            path=path,
            data=data,
            content_type=content_type,
        )

    async def read_file(
        self, *, user_id: str, path: str, max_bytes: int | None = None
    ) -> bytes:
        return await self.workspace.read_bytes(
            user_id=user_id, path=path, max_bytes=max_bytes
        )

    async def list_files(
        self, *, user_id: str, prefix: str | None = None
    ) -> list[WorkspaceFile]:
        return await self.workspace.list_files(user_id=user_id, prefix=prefix)

    async def delete_file(self, *, user_id: str, path: str) -> bool:
        return await self.workspace.delete(user_id=user_id, path=path)

    async def cleanup_workspace(self, user_id: str) -> None:
        await self.workspace.cleanup(user_id)

    async def cleanup_idle_sandboxes(self, max_idle_seconds: int | None = None) -> int:
        return await self.sandbox.cleanup_idle(
            max_idle_seconds or self.settings.sandbox_idle_ttl_seconds
        )

    async def acquire_user_slot(
        self, user_id: str, task_id: str, *, ttl_seconds: int | None = None
    ) -> UserLease | None:
        return await self.leases.acquire(user_id, task_id, ttl_seconds=ttl_seconds)

    async def release_user_slot(self, user_id: str, task_id: str) -> bool:
        return await self.leases.release(user_id, task_id)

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
    ) -> ToolResult:
        return await self.sandbox.execute_tool(
            user_id=user_id,
            task_id=task_id,
            tool_name=tool_name,
            arguments=arguments,
            timeout_seconds=timeout_seconds,
            conversation_id=conversation_id,
            traceparent=traceparent,
        )

    async def check_operation(
        self,
        *,
        user_id: str,
        action: str,
        path: str | None = None,
        size_bytes: int | None = None,
    ) -> OperationCheck:
        return await self.workspace.check_operation(
            user_id=user_id,
            action=action,
            path=path,
            size_bytes=size_bytes,
        )

    async def sync_workspace(
        self, *, user_id: str, paths: list[str] | None = None
    ) -> WorkspaceInfo:
        return await self.workspace.sync_workspace(user_id=user_id, paths=paths)

    async def run_shell(
        self,
        *,
        user_id: str,
        task_id: str,
        command: str,
        shell: str = "bash",
        cwd: str | None = None,
        timeout_seconds: int | None = None,
        conversation_id: str | None = None,
        traceparent: str | None = None,
    ) -> ExecResult:
        return await self.sandbox.run_shell(
            user_id=user_id,
            task_id=task_id,
            command=command,
            shell=shell,
            cwd=cwd,
            timeout_seconds=timeout_seconds,
            conversation_id=conversation_id,
            traceparent=traceparent,
        )

    async def cancel(self, user_id: str) -> bool:
        return await self.sandbox.cancel(user_id)

    async def health(self) -> bool:
        return await self.sandbox.health()
