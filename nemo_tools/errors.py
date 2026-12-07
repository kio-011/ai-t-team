"""Коды ошибок инструментов (совпадают с docs/tool-runner.md участника 3)."""

from __future__ import annotations

INVALID_REQUEST = "invalid_request"
TOOL_NOT_FOUND = "tool_not_found"
TOOL_ERROR = "tool_error"
NOT_FOUND = "not_found"
INVALID_PATH = "invalid_path"
PATH_OUTSIDE_WORKSPACE = "path_outside_workspace"
QUOTA_EXCEEDED = "quota_exceeded"
FILE_TOO_LARGE = "file_too_large"
TIMEOUT = "timeout"
# Не из списка участника 3: файл не является текстом в кодировке UTF-8.
BINARY_FILE = "binary_file"


class ToolError(Exception):
    """Ожидаемая ошибка инструмента: превращается в ToolResult, а не падение."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def tool_error_from_os(exc: OSError, path: str = "") -> ToolError:
    """Переводит ошибку файловой системы в понятную ошибку инструмента."""
    where = f": {path}" if path else ""
    if isinstance(exc, FileNotFoundError):
        return ToolError(NOT_FOUND, f"Не найдено{where}")
    if isinstance(exc, IsADirectoryError):
        return ToolError(INVALID_PATH, f"Это каталог, а не файл{where}")
    if isinstance(exc, NotADirectoryError):
        return ToolError(INVALID_PATH, f"Это не каталог{where}")
    if isinstance(exc, PermissionError):
        return ToolError(TOOL_ERROR, f"Нет прав доступа{where}")
    return ToolError(TOOL_ERROR, f"Ошибка файловой системы{where}: {exc.strerror or exc}")
