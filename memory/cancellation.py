"""Кооперативная отмена долгих операций (compaction, memory retrieval).

Контракт согласован с П4: отмена приходит из API/Worker как флаг/событие и
проверяется перед и после каждого вызова LLM. Частичный context_snapshot при
отмене не сохраняется.
"""

from __future__ import annotations

import asyncio
from typing import Protocol


class CancellationToken(Protocol):
    def is_cancelled(self) -> bool: ...


class NullCancellationToken:
    def is_cancelled(self) -> bool:
        return False


class EventCancellationToken:
    def __init__(self, event: asyncio.Event | None = None) -> None:
        self.event = event or asyncio.Event()

    def cancel(self) -> None:
        self.event.set()

    def is_cancelled(self) -> bool:
        return self.event.is_set()


class CompactionCancelled(Exception):
    """Compaction прерван; снимок не сохранён."""

    code = "cancelled"


def ensure_not_cancelled(token: CancellationToken | None) -> None:
    if token is not None and token.is_cancelled():
        raise CompactionCancelled("Операция отменена пользователем")


NULL_CANCELLATION = NullCancellationToken()
