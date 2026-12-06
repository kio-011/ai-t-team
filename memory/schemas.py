"""Общие dataclass-структуры памяти и контекста.

Формат Message / ToolCall / ToolResult согласован с П1 (Agent Core) и П4
(history API). Идентификаторы - строки UUID, чтобы без потерь ходить в JSON.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

Role = Literal["user", "assistant", "tool", "system"]


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)

    def to_openai(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": json.dumps(self.arguments, ensure_ascii=False),
            },
        }

    @classmethod
    def from_openai(cls, payload: dict[str, Any]) -> ToolCall:
        fn = payload.get("function", {})
        raw_args = fn.get("arguments") or {}
        if isinstance(raw_args, str):
            try:
                raw_args = json.loads(raw_args)
            except json.JSONDecodeError:
                raw_args = {"_raw": raw_args}
        return cls(
            id=str(payload.get("id") or new_id()),
            name=str(fn.get("name") or ""),
            arguments=dict(raw_args),
        )


@dataclass(slots=True)
class Message:
    id: str
    user_id: str
    conversation_id: str
    role: Role
    content: str | None
    created_at: datetime
    task_id: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    token_count: int | None = None

    def to_openai(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.tool_calls:
            payload["tool_calls"] = [tc.to_openai() for tc in self.tool_calls]
        if self.tool_call_id:
            payload["tool_call_id"] = self.tool_call_id
        if self.name:
            payload["name"] = self.name
        return payload


@dataclass(slots=True)
class MemoryRecord:
    id: str
    user_id: str
    content: str
    kind: str
    metadata: dict[str, Any]
    created_at: datetime
    updated_at: datetime


@dataclass(slots=True)
class MemoryHit:
    memory: MemoryRecord
    score: float


@dataclass(slots=True)
class ContextSnapshot:
    id: str
    conversation_id: str
    summary: str
    from_message_id: str | None
    to_message_id: str | None
    covers_until: datetime | None
    token_count: int | None
    created_at: datetime
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ContextBundle:
    """Готовый контекст для LLM. messages - в формате OpenAI."""

    messages: list[dict[str, Any]]
    used_tokens: int
    budget_tokens: int
    needs_compaction: bool
    included_message_ids: list[str]
    omitted_messages: int = 0
    summary: str | None = None
    truncated: bool = False


@dataclass(slots=True)
class CompactionResult:
    snapshot: ContextSnapshot
    summarized_messages: int
    summary_tokens: int


@dataclass(slots=True)
class CallContext:
    """Контекст выполнения, прокидываемый из Worker/Agent Core."""

    user_id: str | None = None
    conversation_id: str | None = None
    task_id: str | None = None
    trace_id: str | None = None
    request_id: str | None = None
    source: str | None = None
