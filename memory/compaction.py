"""Compaction: сжатие старой истории в summary с сохранением исходных сообщений."""

from __future__ import annotations

import json
import logging

from memory.cancellation import (
    CancellationToken,
    CompactionCancelled,
    ensure_not_cancelled,
)
from memory.context import group_turns
from memory.llm import LLMClient, LLMInvalidResponse
from memory.repository import ShortTermMemory
from memory.schemas import CallContext, CompactionResult, Message
from memory.snapshots import SnapshotStore
from memory.tokens import DEFAULT_TOKEN_COUNTER, TokenCounter
from observability.tracing import set_span_attributes, span

logger = logging.getLogger(__name__)

SUMMARY_SYSTEM_PROMPT = """Ты - модуль compaction персонального ассистента «nemo».
Сожми старую часть диалога так, чтобы ассистент не потерял важное.

Сохрани:
- факты о пользователе, его предпочтения и ограничения;
- незавершённые задачи и их состояние;
- какие инструменты вызывались, с какими аргументами и с каким результатом (кратко);
- договорённости, даты, имена, числа;
- контекст, нужный для продолжения разговора.

Не выдумывай. Не добавляй советы. Верни только резюме на русском языке
в виде коротких разделов: «Факты», «Предпочтения», «Незавершённые задачи»,
«Контекст». Если раздел пуст - пропусти его.
"""


class Compactor:
    def __init__(
        self,
        short_term: ShortTermMemory,
        snapshots: SnapshotStore,
        llm: LLMClient,
        *,
        token_counter: TokenCounter | None = None,
        context_window: int = 32768,
        compaction_threshold: float = 0.70,
        keep_turns: int = 3,
        max_output_tokens: int = 1024,
        min_messages_to_summarize: int = 2,
    ) -> None:
        self.short_term = short_term
        self.snapshots = snapshots
        self.llm = llm
        self.tokens = token_counter or DEFAULT_TOKEN_COUNTER
        self.context_window = context_window
        self.compaction_threshold = compaction_threshold
        self.keep_turns = keep_turns
        self.max_output_tokens = max_output_tokens
        self.min_messages_to_summarize = min_messages_to_summarize

    async def maybe_compact(
        self,
        conversation_id: str,
        *,
        cancellation: CancellationToken | None = None,
        context: CallContext | None = None,
        force: bool = False,
    ) -> CompactionResult | None:
        snapshot = await self.snapshots.get_latest(conversation_id)
        history = await self.short_term.get_messages_after(
            conversation_id,
            after=snapshot.covers_until if snapshot else None,
            after_id=snapshot.to_message_id if snapshot else None,
        )
        total = self.tokens.count_text(snapshot.summary if snapshot else None)
        total += sum(self.tokens.count_messages([m.to_openai()]) for m in history)
        budget = self.llm.model_config.context_window - self.llm.model_config.max_output_tokens
        if not force and total <= self.compaction_threshold * budget:
            return None
        return await self.compact(
            conversation_id, cancellation=cancellation, context=context, force=force
        )

    async def compact(
        self,
        conversation_id: str,
        *,
        keep_turns: int | None = None,
        cancellation: CancellationToken | None = None,
        context: CallContext | None = None,
        force: bool = False,
    ) -> CompactionResult | None:
        with span("memory.compact", {"force": force}) as compact_span:
            result = await self._compact(
                conversation_id,
                keep_turns=keep_turns,
                cancellation=cancellation,
                context=context,
                force=force,
            )
            set_span_attributes(compact_span, **{"memory.compacted": result is not None})
            return result

    async def _compact(
        self,
        conversation_id: str,
        *,
        keep_turns: int | None = None,
        cancellation: CancellationToken | None = None,
        context: CallContext | None = None,
        force: bool = False,
    ) -> CompactionResult | None:
        ensure_not_cancelled(cancellation)
        snapshot = await self.snapshots.get_latest(conversation_id)
        history = await self.short_term.get_messages_after(
            conversation_id,
            after=snapshot.covers_until if snapshot else None,
            after_id=snapshot.to_message_id if snapshot else None,
        )
        if not history:
            return None

        keep = self.keep_turns if keep_turns is None else max(0, keep_turns)
        turns = group_turns(history)
        old_turns = turns[:-keep] if keep else turns
        old_messages = [message for turn in old_turns for message in turn]
        if not old_messages:
            return None
        if len(old_messages) < self.min_messages_to_summarize and not force:
            return None

        previous_summary = snapshot.summary if snapshot else None
        prompt = self._build_prompt(previous_summary, old_messages)
        ensure_not_cancelled(cancellation)

        llm_context = CallContext(
            user_id=old_messages[0].user_id,
            conversation_id=conversation_id,
            task_id=context.task_id if context else old_messages[-1].task_id,
            trace_id=context.trace_id if context else None,
        )
        response = await self.llm.complete(
            prompt,
            temperature=0.0,
            max_tokens=self.max_output_tokens,
            context=llm_context,
        )
        # Отмена могла прийти, пока модель генерировала резюме.
        if cancellation is not None and cancellation.is_cancelled():
            raise CompactionCancelled("Compaction отменён после вызова LLM")

        summary = (response.content or "").strip()
        if not summary:
            raise LLMInvalidResponse("Compaction вернул пустое резюме")

        ensure_not_cancelled(cancellation)
        saved = await self.snapshots.add(
            conversation_id=conversation_id,
            summary=summary,
            from_message_id=old_messages[0].id,
            to_message_id=old_messages[-1].id,
            covers_until=old_messages[-1].created_at,
            token_count=self.tokens.count_text(summary),
            metadata={
                "strategy": "llm_summary",
                "summarized_messages": len(old_messages),
                "keep_turns": keep,
                "model": response.model,
                "previous_snapshot_id": snapshot.id if snapshot else None,
            },
        )
        logger.info(
            "compaction completed",
            extra={
                "conversation_id": conversation_id,
                "summarized_messages": len(old_messages),
                "summary_tokens": saved.token_count,
            },
        )
        return CompactionResult(
            snapshot=saved,
            summarized_messages=len(old_messages),
            summary_tokens=saved.token_count or 0,
        )

    # ------------------------------------------------------------------ utils

    def _build_prompt(
        self, previous_summary: str | None, messages: list[Message]
    ) -> list[dict[str, str]]:
        rendered = self._render_history(messages)
        parts: list[str] = []
        if previous_summary:
            parts.append("Ранее уже было сохранено резюме:\n" + previous_summary)
        parts.append("Старая часть диалога:\n" + rendered)
        parts.append(
            "Сформируй обновлённое резюме с учётом ранее сохранённого. "
            "Не теряй незавершённые задачи и факты о пользователе."
        )
        return [
            {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
            {"role": "user", "content": "\n\n".join(parts)},
        ]

    def _render_history(self, messages: list[Message]) -> str:
        lines: list[str] = []
        for index, message in enumerate(messages, start=1):
            if message.role == "tool":
                text = f"tool[{message.name or 'unknown'}] -> {message.content or ''}"
            elif message.role == "assistant" and message.tool_calls:
                calls = ", ".join(
                    f"{call.name}({json.dumps(call.arguments, ensure_ascii=False)})"
                    for call in message.tool_calls
                )
                text = (message.content or "") + f" [вызовы: {calls}]"
            else:
                text = message.content or ""
            if len(text) > 4000:
                text = text[:4000] + " ...[обрезано]"
            lines.append(f"{index}. {message.role}: {text}")

        full = "\n".join(lines)
        # Не отправляем в compaction больше ~55% окна модели.
        char_cap = int(self.context_window * 3.5 * 0.55)
        if len(full) > char_cap:
            half = char_cap // 2
            full = (
                full[:half]
                + "\n[...середина старой истории пропущена для compaction...]\n"
                + full[-half:]
            )
        return full
