"""Хранилище снимков compaction (context_snapshots)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from memory.repository import as_uuid
from memory.schemas import ContextSnapshot
from storage.models import ContextSnapshotRow


def row_to_snapshot(row: ContextSnapshotRow) -> ContextSnapshot:
    return ContextSnapshot(
        id=str(row.id),
        conversation_id=str(row.conversation_id),
        summary=row.summary,
        from_message_id=str(row.from_message_id) if row.from_message_id else None,
        to_message_id=str(row.to_message_id) if row.to_message_id else None,
        covers_until=row.covers_until,
        token_count=row.token_count,
        created_at=row.created_at,
        metadata=dict(row.meta or {}),
    )


class SnapshotStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = session_factory

    async def get_latest(self, conversation_id: str) -> ContextSnapshot | None:
        stmt = (
            select(ContextSnapshotRow)
            .where(ContextSnapshotRow.conversation_id == as_uuid(conversation_id))
            .order_by(ContextSnapshotRow.created_at.desc(), ContextSnapshotRow.id.desc())
            .limit(1)
        )
        async with self.session_factory() as session:
            row = (await session.execute(stmt)).scalars().first()
        return row_to_snapshot(row) if row else None

    async def add(
        self,
        *,
        conversation_id: str,
        summary: str,
        from_message_id: str | None = None,
        to_message_id: str | None = None,
        covers_until: datetime | None = None,
        token_count: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ContextSnapshot:
        row = ContextSnapshotRow(
            id=uuid.uuid4(),
            conversation_id=as_uuid(conversation_id),
            summary=summary,
            from_message_id=as_uuid(from_message_id) if from_message_id else None,
            to_message_id=as_uuid(to_message_id) if to_message_id else None,
            covers_until=covers_until,
            token_count=token_count,
            meta=metadata or {},
            created_at=datetime.now(UTC),
        )
        async with self.session_factory() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
        return row_to_snapshot(row)

    async def list(self, conversation_id: str, *, limit: int = 20) -> list[ContextSnapshot]:
        stmt = (
            select(ContextSnapshotRow)
            .where(ContextSnapshotRow.conversation_id == as_uuid(conversation_id))
            .order_by(ContextSnapshotRow.created_at.desc())
            .limit(limit)
        )
        async with self.session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [row_to_snapshot(row) for row in rows]
