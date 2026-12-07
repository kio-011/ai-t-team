"""Context Manager: сборка контекста под лимит модели и признак compaction."""

from __future__ import annotations

from typing import Any

from memory.llm import ModelConfig
from memory.repository import ShortTermMemory
from memory.schemas import ContextBundle, Message
from memory.snapshots import SnapshotStore
from memory.tokens import DEFAULT_TOKEN_COUNTER, TokenCounter

ROLE_LABELS = {
    "user": "Пользователь",
    "assistant": "Ассистент",
    "tool": "Инструмент",
    "system": "Система",
}


def group_turns(messages: list[Message]) -> list[list[Message]]:
    """Группирует сообщения в ходы, чтобы не разрывать tool_call и tool_result."""
    turns: list[list[Message]] = []
    for message in messages:
        if message.role in ("user", "system") or not turns:
            turns.append([message])
        else:
            turns[-1].append(message)
    return turns


class ContextManager:
    """Собирает контекст из summary + последних сообщений.

    Алгоритм:
    1. Берётся последний context_snapshot (если есть) как summary.
    2. Загружается история после covers_until.
    3. Сообщения группируются в ходы; ходы добавляются с конца, пока влезают
       в бюджет (context_window - max_output - safety).
    4. Если что-то не влезло или история превысила порог - needs_compaction=True.
    """

    def __init__(
        self,
        short_term: ShortTermMemory,
        snapshots: SnapshotStore | None = None,
        *,
        model_config: ModelConfig | None = None,
        token_counter: TokenCounter | None = None,
        context_window: int = 32768,
        max_output_tokens: int = 4096,
        safety_tokens: int = 512,
        compaction_threshold: float = 0.70,
        min_budget_tokens: int = 1024,
    ) -> None:
        self.short_term = short_term
        self.snapshots = snapshots
        self.tokens = token_counter or DEFAULT_TOKEN_COUNTER
        self.context_window = model_config.context_window if model_config else context_window
        self.max_output_tokens = (
            model_config.max_output_tokens if model_config else max_output_tokens
        )
        self.safety_tokens = safety_tokens
        self.compaction_threshold = compaction_threshold
        self.min_budget_tokens = min_budget_tokens

    def budget(self, max_output_tokens: int | None = None) -> int:
        max_out = max_output_tokens or self.max_output_tokens
        return max(
            self.min_budget_tokens,
            self.context_window - max_out - self.safety_tokens,
        )

    async def build_context(
        self,
        conversation_id: str,
        *,
        system_prompt: str | None = None,
        max_output_tokens: int | None = None,
        summary_override: str | None = None,
    ) -> ContextBundle:
        snapshot = (
            await self.snapshots.get_latest(conversation_id) if self.snapshots else None
        )
        summary = (
            summary_override
            if summary_override is not None
            else (snapshot.summary if snapshot else None)
        )
        history = await self.short_term.get_messages_after(
            conversation_id,
            after=snapshot.covers_until if snapshot else None,
            after_id=snapshot.to_message_id if snapshot else None,
        )

        base: list[dict[str, Any]] = []
        if system_prompt:
            base.append({"role": "system", "content": system_prompt})
        if summary:
            base.append(
                {
                    "role": "system",
                    "content": "Сводка предыдущей части диалога:\n" + summary,
                }
            )
        base_tokens = self.tokens.count_messages(base)

        budget = self.budget(max_output_tokens)
        available = max(0, budget - base_tokens)

        turns = group_turns(history)
        payloads_by_turn: list[tuple[list[dict[str, Any]], int]] = [
            ([message.to_openai() for message in turn], self.tokens.count_messages(
                [message.to_openai() for message in turn]
            ))
            for turn in turns
        ]
        total_history_tokens = base_tokens + sum(count for _, count in payloads_by_turn)

        selected: list[dict[str, Any]] = []
        included_ids: list[str] = []
        used = 0
        omitted = 0
        truncated = False

        for index in range(len(turns) - 1, -1, -1):
            payloads, count = payloads_by_turn[index]
            if used + count <= available:
                selected = payloads + selected
                included_ids = [message.id for message in turns[index]] + included_ids
                used += count
                continue

            if not selected:
                fitted, fitted_tokens, was_truncated = self._truncate_payloads(
                    payloads, available
                )
                selected = fitted + selected
                included_ids = [message.id for message in turns[index]] + included_ids
                used += fitted_tokens
                truncated = truncated or was_truncated
                omitted += sum(len(turn) for turn in turns[:index])
            else:
                omitted += sum(len(turn) for turn in turns[:index] + [turns[index]])
            break

        needs_compaction = (
            omitted > 0
            or truncated
            or total_history_tokens > self.compaction_threshold * budget
        )

        return ContextBundle(
            messages=base + selected,
            used_tokens=base_tokens + used,
            budget_tokens=budget,
            needs_compaction=needs_compaction,
            included_message_ids=included_ids,
            omitted_messages=omitted,
            summary=summary,
            truncated=truncated,
        )

    async def should_compact(self, conversation_id: str) -> bool:
        snapshot = (
            await self.snapshots.get_latest(conversation_id) if self.snapshots else None
        )
        history = await self.short_term.get_messages_after(
            conversation_id,
            after=snapshot.covers_until if snapshot else None,
            after_id=snapshot.to_message_id if snapshot else None,
        )
        total = self.tokens.count_text(snapshot.summary if snapshot else None)
        total += sum(self.tokens.count_messages([m.to_openai()]) for m in history)
        return total > self.compaction_threshold * self.budget()

    # ------------------------------------------------------------------ utils

    def _truncate_payloads(
        self, payloads: list[dict[str, Any]], max_tokens: int
    ) -> tuple[list[dict[str, Any]], int, bool]:
        """Аварийная обрезка одного слишком большого хода (например, огромный tool result)."""
        if not payloads:
            return [], 0, False
        max_tokens = max(64, max_tokens)
        copies = [dict(item) for item in payloads]
        per_message = max(32, max_tokens // len(copies))
        char_budget = int(per_message * 3.5)
        truncated = False

        for item in copies:
            content = item.get("content")
            if isinstance(content, str) and len(content) > char_budget:
                item["content"] = (
                    content[:char_budget] + "\n\n[...вывод обрезан из-за лимита контекста...]"
                )
                truncated = True

        count = self.tokens.count_messages(copies)
        while count > max_tokens and len(copies) > 1:
            copies.pop(0)
            count = self.tokens.count_messages(copies)
            truncated = True
        return copies, count, truncated
