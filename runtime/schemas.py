"""Структуры runtime-слоя: workspace, lease, результаты инструментов."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(slots=True)
class ToolResult:
    ok: bool
    content: str
    error_code: str | None = None
    truncated: bool = False
    extra_instructions: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def success(cls, content: str, **kwargs: Any) -> ToolResult:
        return cls(ok=True, content=content, **kwargs)

    @classmethod
    def failure(cls, content: str, *, error_code: str, **kwargs: Any) -> ToolResult:
        return cls(ok=False, content=content, error_code=error_code, **kwargs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "content": self.content,
            "error_code": self.error_code,
            "truncated": self.truncated,
            "extra_instructions": self.extra_instructions,
            "metadata": self.metadata,
        }


@dataclass(slots=True)
class ExecResult:
    stdout: str
    stderr: str
    exit_code: int
    duration_ms: int
    timed_out: bool = False
    truncated: bool = False


@dataclass(slots=True)
class WorkspaceFile:
    id: str
    user_id: str
    path: str
    size_bytes: int
    sha256: str
    content_type: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(slots=True)
class WorkspaceInfo:
    user_id: str
    host_path: str
    container_path: str
    used_bytes: int
    quota_bytes: int
    file_count: int


@dataclass(slots=True)
class OperationCheck:
    allowed: bool
    error_code: str | None = None
    message: str | None = None
    free_bytes: int = 0
    used_bytes: int = 0


@dataclass(slots=True)
class UserLease:
    user_id: str
    task_id: str
    acquired_at: datetime
    lease_until: datetime
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ToolSpec:
    """Метаданные инструмента, которые отдаёт П2 и регистрирует П1."""

    name: str
    description: str
    parameters: dict[str, Any]
    executor: str  # sandbox / service / mcp
    available: bool = True
    unavailable_reason: str | None = None
