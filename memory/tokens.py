"""Подсчёт токенов для Context Manager.

Точный tokenizer Qwen может быть недоступен. По умолчанию используется
консервативная оценка (намеренно завышает), чтобы не выйти за окно модели.
Если П1 предоставляет count_tokens(), достаточно реализовать протокол
TokenCounter и передать его в ContextManager.
"""

from __future__ import annotations

import json
import math
from typing import Any, Protocol


class TokenCounter(Protocol):
    def count_text(self, text: str | None) -> int: ...

    def count_messages(self, messages: list[dict[str, Any]]) -> int: ...


class ConservativeTokenCounter:
    """Оценка: ~3.5 символа на токен + накладные расходы на сообщение."""

    def __init__(
        self,
        *,
        chars_per_token: float = 3.5,
        per_message_overhead: int = 4,
        per_tool_call_overhead: int = 8,
    ) -> None:
        self.chars_per_token = max(chars_per_token, 1.0)
        self.per_message_overhead = per_message_overhead
        self.per_tool_call_overhead = per_tool_call_overhead

    def count_text(self, text: str | None) -> int:
        if not text:
            return 0
        return max(1, math.ceil(len(text) / self.chars_per_token))

    def count_messages(self, messages: list[dict[str, Any]]) -> int:
        total = 0
        for message in messages:
            total += self.per_message_overhead
            total += self.count_text(message.get("content"))
            role = message.get("role")
            name = message.get("name")
            if role:
                total += 1
            if name:
                total += self.count_text(str(name))
            for call in message.get("tool_calls") or []:
                total += self.per_tool_call_overhead
                total += self.count_text(json.dumps(call, ensure_ascii=False))
            if message.get("tool_call_id"):
                total += 1
        return total


DEFAULT_TOKEN_COUNTER = ConservativeTokenCounter()
