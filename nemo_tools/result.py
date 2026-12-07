"""Результат инструмента.

Формат совпадает с `runtime.schemas.ToolResult` участника 3: runner печатает
`to_dict()` одной JSON-строкой. Копия нужна, чтобы не тянуть в образ весь
пакет `runtime` (SQLAlchemy, Docker SDK и другое).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from nemo_tools.errors import ToolError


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

    @classmethod
    def from_error(cls, error: ToolError) -> ToolResult:
        return cls.failure(error.message, error_code=error.code)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "content": self.content,
            "error_code": self.error_code,
            "truncated": self.truncated,
            "extra_instructions": self.extra_instructions,
            "metadata": self.metadata,
        }
