"""Ошибки runtime-слоя П3."""

from __future__ import annotations


class RuntimeFailure(Exception):
    code = "runtime_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)


class InvalidUserId(RuntimeFailure):
    code = "invalid_user_id"


class InvalidPath(RuntimeFailure):
    code = "invalid_path"


class PathOutsideWorkspace(RuntimeFailure):
    code = "path_outside_workspace"


class WorkspaceNotFound(RuntimeFailure):
    code = "not_found"


class QuotaExceeded(RuntimeFailure):
    code = "quota_exceeded"


class FileTooLarge(RuntimeFailure):
    code = "file_too_large"


class LeaseBusy(RuntimeFailure):
    code = "user_busy"


class SandboxUnavailable(RuntimeFailure):
    code = "sandbox_unavailable"


class SandboxTimeout(RuntimeFailure):
    code = "timeout"


class ToolExecutionError(RuntimeFailure):
    code = "tool_error"
