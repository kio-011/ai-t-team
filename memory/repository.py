"""Краткосрочная память: сообщения, tool calls и tool results."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from memory.schemas import Message, Role, ToolCall
from memory.tokens import DEFAULT_TOKEN_COUNTER, TokenCounter
from storage.models import MessageRow

logger = logging.getLogger(__name__)


def as_uuid(value: str | uuid.UUID | None) -> uuid.UUID | None:
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    return uuid.UUID(str(value))


def row_to_message(row: MessageRow) -> Message:
    calls = [ToolCall.from_openai(item) for item in (row.tool_calls or [])]
    return Message(
        id=str(row.id),
        user_id=str(row.user_id),
        conversation_id=str(row.conversation_id),
        task_id=str(row.task_id) if row.task_id else None,
        role=row.role,  # type: ignore[arg-type]
        content=row.content,
        tool_calls=calls,
        tool_call_id=row.tool_call_id,
        name=row.name,
        metadata=dict(row.meta or {}),
        token_count=row.token_count,
        created_at=row.created_at,
    )


class ShortTermMemory:
    """История диалога. Единственный писатель таблицы messages - этот класс."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        token_counter: TokenCounter | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.tokens = token_counter or DEFAULT_TOKEN_COUNTER

    # ------------------------------------------------------------------ write

    async def add_message(
        self,
        *,
        user_id: str,
        conversation_id: str,
        role: Role,
        content: str | None = None,
        task_id: str | None = None,
        tool_calls: list[ToolCall] | list[dict[str, Any]] | None = None,
        tool_call_id: str | None = None,
        name: str | None = None,
        metadata: dict[str, Any] | None = None,
        message_id: str | None = None,
        created_at: datetime | None = None,
        token_count: int | None = None,
        session: AsyncSession | None = None,
    ) -> Message:
        call_payloads = [
            call.to_openai() if isinstance(call, ToolCall) else dict(call)
            for call in (tool_calls or [])
        ]
        count_payload = {"role": role, "content": content}
        if call_payloads:
            count_payload["tool_calls"] = call_payloads
        if name:
            count_payload["name"] = name
        if tool_call_id:
            count_payload["tool_call_id"] = tool_call_id

        row = MessageRow(
            id=as_uuid(message_id) if message_id else uuid.uuid4(),
            user_id=as_uuid(user_id),
            conversation_id=as_uuid(conversation_id),
            task_id=as_uuid(task_id),
            role=role,
            content=content,
            tool_calls=call_payloads or None,
            tool_call_id=tool_call_id,
            name=name,
            meta=metadata or {},
            token_count=token_count
            if token_count is not None
            else self.tokens.count_messages([count_payload]),
            created_at=created_at or datetime.now(UTC),
        )
        if session is not None:
            session.add(row)
            await session.flush()
            return row_to_message(row)
        async with self.session_factory() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
        return row_to_message(row)

    async def add_user_message(
        self,
        *,
        user_id: str,
        conversation_id: str,
        content: str,
        task_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Message:
        return await self.add_message(
            user_id=user_id,
            conversation_id=conversation_id,
            task_id=task_id,
            role="user",
            content=content,
            metadata=metadata,
        )

    async def add_assistant_message(
        self,
        *,
        user_id: str,
        conversation_id: str,
        content: str | None,
        task_id: str | None = None,
        tool_calls: list[ToolCall] | list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Message:
        return await self.add_message(
            user_id=user_id,
            conversation_id=conversation_id,
            task_id=task_id,
            role="assistant",
            content=content,
            tool_calls=tool_calls,
            metadata=metadata,
        )

    async def add_tool_call(
        self,
        *,
        user_id: str,
        conversation_id: str,
        task_id: str | None,
        tool_call_id: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        content: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Message:
        """Сохраняет assistant-сообщение с одним tool_call."""
        call = ToolCall(id=tool_call_id, name=tool_name, arguments=arguments or {})
        return await self.add_message(
            user_id=user_id,
            conversation_id=conversation_id,
            task_id=task_id,
            role="assistant",
            content=content,
            tool_calls=[call],
            metadata=metadata,
        )

    async def add_tool_result(
        self,
        *,
        user_id: str,
        conversation_id: str,
        task_id: str | None,
        tool_call_id: str,
        tool_name: str,
        content: str,
        ok: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> Message:
        merged = {"ok": ok, **(metadata or {})}
        return await self.add_message(
            user_id=user_id,
            conversation_id=conversation_id,
            task_id=task_id,
            role="tool",
            content=content,
            tool_call_id=tool_call_id,
            name=tool_name,
            metadata=merged,
        )

    # ------------------------------------------------------------------- read

    async def get_message(self, message_id: str) -> Message | None:
        async with self.session_factory() as session:
            row = await session.get(MessageRow, as_uuid(message_id))
        return row_to_message(row) if row else None

    async def get_messages(
        self,
        conversation_id: str,
        *,
        limit: int = 50,
        before_id: str | None = None,
    ) -> list[Message]:
        """Последние N сообщений, по возрастанию времени (для отображения)."""
        limit = max(1, min(limit, 500))
        stmt = select(MessageRow).where(
            MessageRow.conversation_id == as_uuid(conversation_id)
        )
        if before_id:
            async with self.session_factory() as session:
                anchor = await session.get(MessageRow, as_uuid(before_id))
            if anchor is None:
                return []
            stmt = stmt.where(
                or_(
                    MessageRow.created_at < anchor.created_at,
                    and_(
                        MessageRow.created_at == anchor.created_at,
                        MessageRow.id < anchor.id,
                    ),
                )
            )
        stmt = stmt.order_by(MessageRow.created_at.desc(), MessageRow.id.desc()).limit(limit)
        async with self.session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [row_to_message(row) for row in reversed(rows)]

    async def get_history(
        self,
        conversation_id: str,
        *,
        limit: int = 50,
        before_id: str | None = None,
    ) -> list[Message]:
        return await self.get_messages(conversation_id, limit=limit, before_id=before_id)

    async def get_messages_after(
        self,
        conversation_id: str,
        *,
        after: datetime | None = None,
        after_id: str | None = None,
        limit: int = 2000,
    ) -> list[Message]:
        stmt = select(MessageRow).where(
            MessageRow.conversation_id == as_uuid(conversation_id)
        )
        if after is not None:
            if after_id:
                anchor_id = as_uuid(after_id)
                stmt = stmt.where(
                    or_(
                        MessageRow.created_at > after,
                        and_(
                            MessageRow.created_at == after,
                            MessageRow.id > anchor_id,
                        ),
                    )
                )
            else:
                stmt = stmt.where(MessageRow.created_at > after)
        stmt = stmt.order_by(MessageRow.created_at.asc(), MessageRow.id.asc()).limit(limit)
        async with self.session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [row_to_message(row) for row in rows]

    async def get_task_messages(self, task_id: str, *, limit: int = 500) -> list[Message]:
        stmt = (
            select(MessageRow)
            .where(MessageRow.task_id == as_uuid(task_id))
            .order_by(MessageRow.created_at.asc(), MessageRow.id.asc())
            .limit(limit)
        )
        async with self.session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [row_to_message(row) for row in rows]

    async def count_messages(
        self,
        conversation_id: str,
        *,
        after: datetime | None = None,
    ) -> int:
        stmt = select(func.count(MessageRow.id)).where(
            MessageRow.conversation_id == as_uuid(conversation_id)
        )
        if after is not None:
            stmt = stmt.where(MessageRow.created_at > after)
        async with self.session_factory() as session:
            return int((await session.execute(stmt)).scalar_one())
