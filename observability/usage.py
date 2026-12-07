"""Учёт токенов, стоимости и ошибок вызовов LLM.

Каждый вызов модели (chat и embeddings) проходит через LiteLLM и оставляет
одну запись в spend_logs. На этих данных строится дашборд Grafana.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from storage.models import SpendLogRow

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class LLMUsage:
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int | None = None
    status: str = "ok"
    error_code: str | None = None
    user_id: str | None = None
    conversation_id: str | None = None
    task_id: str | None = None
    trace_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class UsageRecorder(Protocol):
    async def record(self, usage: LLMUsage) -> None: ...


class InMemoryUsageRecorder:
    """Для тестов и локальной отладки."""

    def __init__(self) -> None:
        self.items: list[LLMUsage] = []

    async def record(self, usage: LLMUsage) -> None:
        self.items.append(usage)

    def totals(self) -> dict[str, float]:
        return {
            "requests": float(len(self.items)),
            "prompt_tokens": float(sum(u.prompt_tokens for u in self.items)),
            "completion_tokens": float(sum(u.completion_tokens for u in self.items)),
            "total_tokens": float(sum(u.total_tokens for u in self.items)),
            "cost_usd": float(sum(u.cost_usd for u in self.items)),
            "errors": float(sum(1 for u in self.items if u.status != "ok")),
        }


def _as_uuid(value: str | None) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


class DbUsageRecorder:
    """Пишет spend_logs в общую PostgreSQL."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = session_factory

    async def record(self, usage: LLMUsage) -> None:
        row = SpendLogRow(
            user_id=_as_uuid(usage.user_id),
            conversation_id=_as_uuid(usage.conversation_id),
            task_id=_as_uuid(usage.task_id),
            model=usage.model[:128],
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            total_tokens=usage.total_tokens,
            cost_usd=Decimal(str(usage.cost_usd)),
            latency_ms=usage.latency_ms,
            status=usage.status,
            error_code=usage.error_code,
            trace_id=usage.trace_id,
            meta=usage.metadata,
            created_at=usage.created_at,
        )
        async with self.session_factory() as session:
            session.add(row)
            await session.commit()


class NullUsageRecorder:
    async def record(self, usage: LLMUsage) -> None:
        return None


async def safe_record(recorder: UsageRecorder | None, usage: LLMUsage) -> None:
    """Ошибка телеметрии не должна ломать ответ агента."""
    if recorder is None:
        return
    try:
        await recorder.record(usage)
    except Exception:  # noqa: BLE001 - телеметрия не критична
        logger.exception("failed to record LLM usage", extra={"model": usage.model})
