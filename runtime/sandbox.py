"""Docker-sandbox: один контейнер на активного пользователя.

П3 владеет контейнером и лимитами, П2 - образом и кодом инструментов.
Контейнер монтирует только workspace пользователя; Docker Socket, секреты и
остальная файловая система хоста недоступны.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import shlex
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import docker
from docker.errors import APIError, DockerException, ImageNotFound, NotFound
from docker.models.containers import Container
from docker.models.images import Image

from observability.tracing import span
from runtime.errors import (
    FileTooLarge,
    InvalidUserId,
    QuotaExceeded,
    RuntimeFailure,
    SandboxUnavailable,
    ToolExecutionError,
)
from runtime.schemas import ExecResult, OperationCheck, ToolResult
from runtime.workspace import WorkspaceManager

logger = logging.getLogger(__name__)


class DockerSandbox:
    def __init__(
        self,
        workspace: WorkspaceManager,
        *,
        image: str = "nemo-sandbox:latest",
        container_prefix: str = "nemo-sandbox",
        cpu_count: float = 1.0,
        memory_mb: int = 512,
        pids_limit: int = 128,
        default_timeout_seconds: int = 60,
        max_output_bytes: int = 200_000,
        network_enabled: bool = False,
        runner_command: str = "python -m nemo_tools.runner",
        user: str | None = None,
        client: docker.DockerClient | None = None,
    ) -> None:
        self.workspace = workspace
        self.image = image
        self.container_prefix = container_prefix
        self.cpu_count = max(0.1, cpu_count)
        self.memory_mb = max(64, memory_mb)
        self.pids_limit = max(16, pids_limit)
        self.default_timeout_seconds = max(1, default_timeout_seconds)
        self.max_output_bytes = max(1024, max_output_bytes)
        self.network_enabled = network_enabled
        self.runner_command = runner_command
        self.user = user or None
        self._client = client
        self._locks: dict[str, asyncio.Lock] = {}
        self._task_users: dict[str, str] = {}
        self._last_used: dict[str, datetime] = {}

    # ------------------------------------------------------------------ setup

    def _docker(self) -> docker.DockerClient:
        if self._client is None:
            try:
                self._client = docker.from_env()
            except DockerException as exc:
                raise SandboxUnavailable(f"Docker недоступен: {exc}") from exc
        return self._client

    def _lock(self, user_id: str) -> asyncio.Lock:
        return self._locks.setdefault(user_id, asyncio.Lock())

    def _container_name(self, user_id: str) -> str:
        try:
            uid = uuid.UUID(str(user_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise InvalidUserId(f"Некорректный user_id: {user_id!r}") from exc
        return f"{self.container_prefix}-{uid}"

    def _container_cwd(self, user_id: str, cwd: str | None) -> str:
        base = self.workspace.container_path
        if not cwd or cwd in (".", base, base + "/"):
            return base
        relative = cwd
        if relative.startswith(base):
            relative = relative[len(base) :].lstrip("/")
        if not relative:
            return base
        _, normalized = self.workspace.resolve(user_id, relative)
        return f"{base}/{normalized}"

    def _require_image(self, client: docker.DockerClient) -> Image:
        try:
            return client.images.get(self.image)
        except ImageNotFound as exc:
            raise SandboxUnavailable(
                f"Образ sandbox '{self.image}' не найден. "
                "Соберите его из Dockerfile.sandbox участника 2."
            ) from exc

    # -------------------------------------------------------------- lifecycle

    async def ensure_container(self, user_id: str) -> Container:
        async with self._lock(user_id):
            container = await asyncio.to_thread(self._ensure_sync, user_id)
        self._last_used[user_id] = datetime.now(UTC)
        return container

    def _ensure_sync(self, user_id: str) -> Container:
        client = self._docker()
        image = self._require_image(client)
        name = self._container_name(user_id)
        try:
            container = client.containers.get(name)
        except NotFound:
            container = None
        if container is not None:
            container.reload()
            if container.image.id != image.id:
                # Rebuilt sandboxes gain new runtimes on their next use; workspace is a bind mount.
                container.remove(force=True)
                container = None
        if container is not None:
            if container.status != "running":
                container.start()
                container.reload()
            return container

        host_path = str(self.workspace.user_root(user_id, create=True).resolve())
        try:
            return client.containers.run(
                self.image,
                command=["sleep", "infinity"],
                name=name,
                detach=True,
                user=self.user,
                working_dir=self.workspace.container_path,
                volumes={
                    host_path: {"bind": self.workspace.container_path, "mode": "rw"}
                },
                labels={
                    "nemo.managed": "true",
                    "nemo.user_id": str(user_id),
                },
                environment={
                    "PYTHONUNBUFFERED": "1",
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "HOME": "/tmp",
                    "TMPDIR": "/tmp",
                },
                mem_limit=f"{self.memory_mb}m",
                nano_cpus=int(self.cpu_count * 1_000_000_000),
                pids_limit=self.pids_limit,
                network_disabled=not self.network_enabled,
                read_only=True,
                tmpfs={
                    "/tmp": "rw,noexec,nosuid,size=64m",
                    "/run": "rw,noexec,nosuid,size=16m",
                },
                security_opt=["no-new-privileges"],
                cap_drop=["ALL"],
                init=True,
            )
        except ImageNotFound as exc:
            raise SandboxUnavailable(f"Образ sandbox '{self.image}' не найден") from exc
        except APIError as exc:
            raise SandboxUnavailable(f"Не удалось запустить sandbox: {exc}") from exc

    async def health(self) -> bool:
        try:
            await asyncio.to_thread(self._health_sync)
            return True
        except Exception:  # noqa: BLE001 - healthcheck не должен падать
            logger.exception("sandbox healthcheck failed")
            return False

    def _health_sync(self) -> None:
        client = self._docker()
        client.ping()
        self._require_image(client)

    # --------------------------------------------------------------- execution

    async def execute(
        self,
        *,
        user_id: str,
        task_id: str,
        command: str | Sequence[str],
        cwd: str | None = None,
        timeout_seconds: int | None = None,
        environment: dict[str, str] | None = None,
        conversation_id: str | None = None,
        traceparent: str | None = None,
        sync_after: bool = True,
    ) -> ExecResult:
        if isinstance(command, str):
            if not command.strip():
                raise ToolExecutionError("Пустая команда")
            exec_cmd = ["/bin/sh", "-lc", command]
        else:
            exec_cmd = list(command)
            if not exec_cmd:
                raise ToolExecutionError("Пустая команда")

        container_cwd = self._container_cwd(user_id, cwd)
        container = await self.ensure_container(user_id)
        self._task_users[task_id] = user_id
        self._last_used[user_id] = datetime.now(UTC)

        env = {
            "NEMO_USER_ID": str(user_id),
            "NEMO_TASK_ID": str(task_id),
            "NEMO_WORKSPACE_MAX_FILE_BYTES": str(self.workspace.max_file_bytes),
            "NEMO_WORKSPACE_QUOTA_BYTES": str(self.workspace.quota_bytes),
            "NEMO_WORKSPACE_MAX_READ_BYTES": str(self.workspace.max_read_bytes),
        }
        if conversation_id:
            env["NEMO_CONVERSATION_ID"] = str(conversation_id)
        if traceparent:
            env["NEMO_TRACEPARENT"] = str(traceparent)
        if environment:
            env.update({str(k): str(v) for k, v in environment.items()})

        timeout = max(1, timeout_seconds or self.default_timeout_seconds)
        started = time.perf_counter()
        with span(
            "sandbox.execute",
            {
                "user_id": str(user_id),
                "task_id": str(task_id),
                "cwd": container_cwd,
                "timeout_s": timeout,
            },
        ):
            try:
                result = await asyncio.wait_for(
                    asyncio.to_thread(
                        container.exec_run,
                        exec_cmd,
                        workdir=container_cwd,
                        environment=env,
                        demux=True,
                    ),
                    timeout=timeout,
                )
            except TimeoutError:
                await self.cancel(user_id)
                if sync_after:
                    await self.workspace.sync_workspace(user_id=user_id)
                return ExecResult(
                    stdout="",
                    stderr=f"Команда превысила таймаут {timeout} с и была остановлена",
                    exit_code=124,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                    timed_out=True,
                    truncated=False,
                )
            except (APIError, DockerException) as exc:
                raise SandboxUnavailable(f"Ошибка выполнения в sandbox: {exc}") from exc
            finally:
                self._task_users.pop(task_id, None)

        raw_stdout, raw_stderr = result.output if isinstance(result.output, tuple) else (result.output, None)
        stdout, stdout_truncated = self._decode(raw_stdout)
        stderr, stderr_truncated = self._decode(raw_stderr)
        if sync_after:
            await self.workspace.sync_workspace(user_id=user_id)
        return ExecResult(
            stdout=stdout,
            stderr=stderr,
            exit_code=int(result.exit_code),
            duration_ms=int((time.perf_counter() - started) * 1000),
            timed_out=False,
            truncated=stdout_truncated or stderr_truncated,
        )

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
        if not command.strip():
            raise ToolExecutionError("Пустая команда")
        if shell == "bash":
            command_line = ["/bin/bash", "--noprofile", "--norc", "-c", command]
        elif shell == "powershell":
            command_line = ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command]
        else:
            raise ToolExecutionError("Допустимые оболочки: bash, powershell")
        return await self.execute(
            user_id=user_id,
            task_id=task_id,
            command=command_line,
            cwd=cwd,
            timeout_seconds=timeout_seconds,
            conversation_id=conversation_id,
            traceparent=traceparent,
        )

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
        check = await self._check_tool_operation(user_id, tool_name, arguments)
        if check is not None and not check.allowed:
            return ToolResult.failure(
                check.message or "Операция запрещена",
                error_code=check.error_code or "quota_exceeded",
            )

        request = {
            "tool": tool_name,
            "arguments": arguments,
            "workdir": self.workspace.container_path,
            "user_id": str(user_id),
            "task_id": str(task_id),
            "conversation_id": conversation_id,
            "traceparent": traceparent,
        }
        encoded = base64.b64encode(
            json.dumps(request, ensure_ascii=False).encode("utf-8")
        ).decode("ascii")
        command = shlex.split(self.runner_command)
        if not command:
            raise ToolExecutionError("Не задана команда tool-runner")

        result = await self.execute(
            user_id=user_id,
            task_id=task_id,
            command=command,
            timeout_seconds=timeout_seconds,
            environment={"NEMO_TOOL_REQUEST": encoded},
            conversation_id=conversation_id,
            traceparent=traceparent,
            sync_after=False,
        )
        if result.timed_out:
            await self.workspace.sync_workspace(user_id=user_id)
            return ToolResult.failure(
                "Инструмент не успел выполниться", error_code="timeout"
            )

        payload = self._parse_tool_payload(result.stdout)
        if payload is None:
            detail = (result.stderr or result.stdout or "пустой ответ").strip()
            return ToolResult.failure(
                f"Tool-runner вернул некорректный ответ: {detail[:1000]}",
                error_code="tool_error",
            )

        metadata = dict(payload.get("metadata") or {})
        changed_paths = metadata.get("changed_paths")
        sync_paths: list[str] | None = None
        if (
            tool_name != "run_shell"
            and isinstance(changed_paths, list)
            and changed_paths
            and all(isinstance(item, str) for item in changed_paths)
        ):
            sync_paths = changed_paths

        try:
            info = await self.workspace.sync_workspace(
                user_id=user_id, paths=sync_paths
            )
        except (QuotaExceeded, FileTooLarge) as exc:
            return ToolResult.failure(str(exc), error_code=exc.code)
        except RuntimeFailure as exc:
            return ToolResult.failure(str(exc), error_code=exc.code)

        metadata["workspace"] = {
            "used_bytes": info.used_bytes,
            "quota_bytes": info.quota_bytes,
        }
        return ToolResult(
            ok=bool(payload.get("ok")),
            content=str(payload.get("content") or ""),
            error_code=payload.get("error_code"),
            truncated=bool(payload.get("truncated")) or result.truncated,
            extra_instructions=payload.get("extra_instructions"),
            metadata=metadata,
        )

    async def _check_tool_operation(
        self,
        user_id: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> OperationCheck | None:
        if tool_name == "run_shell":
            return await self.workspace.check_operation(
                user_id=user_id,
                action="shell",
            )

        actions = {
            "write_file": "write",
            "edit_file": "edit",
            "delete_file": "delete",
            "remove_file": "delete",
        }
        action = actions.get(tool_name)
        if action is None:
            return None

        path = arguments.get("path")
        if not isinstance(path, str):
            return OperationCheck(
                allowed=False,
                error_code="invalid_path",
                message="Параметр path обязателен",
            )

        size_bytes: int | None = None
        if action == "write":
            content = arguments.get("content")
            if isinstance(content, str):
                size_bytes = len(content.encode("utf-8"))

        return await self.workspace.check_operation(
            user_id=user_id,
            action=action,
            path=path,
            size_bytes=size_bytes,
        )

    @staticmethod
    def _parse_tool_payload(stdout: str) -> dict[str, Any] | None:
        text = stdout.strip()
        if not text:
            return None
        candidates = [text, *reversed(text.splitlines())]
        for candidate in candidates:
            try:
                payload = json.loads(candidate)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                return payload
        return None

    def _decode(self, data: bytes | None) -> tuple[str, bool]:
        if data is None:
            return "", False
        truncated = len(data) > self.max_output_bytes
        if truncated:
            data = data[: self.max_output_bytes]
        text = data.decode("utf-8", errors="replace")
        if truncated:
            text += "\n...[вывод обрезан по лимиту sandbox]"
        return text, truncated

    # --------------------------------------------------------------- lifecycle

    async def cancel(self, user_id: str) -> bool:
        async with self._lock(user_id):
            removed = await asyncio.to_thread(self._cancel_sync, user_id)
        self._last_used.pop(user_id, None)
        return removed

    def _cancel_sync(self, user_id: str) -> bool:
        client = self._docker()
        try:
            container = client.containers.get(self._container_name(user_id))
        except NotFound:
            return False
        try:
            container.stop(timeout=1)
        except (APIError, NotFound):
            pass
        try:
            container.remove(force=True)
        except (APIError, NotFound):
            pass
        return True

    async def cancel_task(self, task_id: str) -> bool:
        user_id = self._task_users.get(task_id)
        if user_id is None:
            return False
        return await self.cancel(user_id)

    async def cleanup_idle(self, max_idle_seconds: int | None = None) -> int:
        ttl = max(60, max_idle_seconds or 900)
        containers = await asyncio.to_thread(self._managed_containers)
        active_users = set(self._task_users.values())
        removed = 0
        now = datetime.now(UTC)
        for container in containers:
            labels = container.labels or {}
            user_id = labels.get("nemo.user_id")
            if not user_id or user_id in active_users:
                continue
            last_used = self._last_used.get(user_id)
            if last_used is not None:
                if (now - last_used).total_seconds() < ttl:
                    continue
            else:
                started_at = container.attrs.get("State", {}).get("StartedAt")
                if not started_at:
                    continue
                try:
                    last_used = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if (now - last_used).total_seconds() < ttl:
                    continue
            async with self._lock(user_id):
                await asyncio.to_thread(self._remove_sync, container)
            self._last_used.pop(user_id, None)
            removed += 1
        return removed

    def _managed_containers(self) -> list[Container]:
        client = self._docker()
        return client.containers.list(all=True, filters={"label": "nemo.managed=true"})

    @staticmethod
    def _remove_sync(container: Container) -> None:
        try:
            container.remove(force=True)
        except (APIError, NotFound):
            pass

    async def cleanup_all(self) -> int:
        containers = await asyncio.to_thread(self._managed_containers)
        for container in containers:
            await asyncio.to_thread(self._remove_sync, container)
        self._last_used.clear()
        return len(containers)

    async def close(self) -> None:
        if self._client is not None:
            await asyncio.to_thread(self._client.close)
            self._client = None
