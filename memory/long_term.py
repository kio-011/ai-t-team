"""Долговременная память: факты, предпочтения и результаты задач.

Семантический поиск: pgvector + cosine distance на PostgreSQL, чистый Python
fallback на SQLite (тесты/локальная разработка без Docker).
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Float, bindparam, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from memory.llm import EmbeddingClient
from memory.repository import as_uuid
from memory.schemas import CallContext, MemoryHit, MemoryRecord
from storage.models import MemoryRow


def _row_to_record(row: MemoryRow) -> MemoryRecord:
    return MemoryRecord(
        id=str(row.id),
        user_id=str(row.user_id),
        content=row.content,
        kind=row.kind,
        metadata=dict(row.meta or {}),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _cosine(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return -1.0
    dot = sum(a * b for a, b in zip(left, right, strict=False))
    norm_left = math.sqrt(sum(a * a for a in left))
    norm_right = math.sqrt(sum(b * b for b in right))
    if norm_left == 0 or norm_right == 0:
        return -1.0
    return dot / (norm_left * norm_right)


class LongTermMemory:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        embedder: EmbeddingClient | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.embedder = embedder

    async def _embed(
        self, content: str, context: CallContext | None = None
    ) -> list[float] | None:
        if self.embedder is None:
            return None
        vectors = await self.embedder.embed([content], context=context)
        return vectors[0] if vectors else None

    async def add(
        self,
        *,
        user_id: str,
        content: str,
        kind: str = "fact",
        metadata: dict[str, Any] | None = None,
        context: CallContext | None = None,
    ) -> MemoryRecord:
        content = content.strip()
        if not content:
            raise ValueError("content must not be empty")
        embedding = await self._embed(content, context)
        now = datetime.now(UTC)
        row = MemoryRow(
            user_id=as_uuid(user_id),
            kind=kind,
            content=content,
            meta=metadata or {},
            embedding=embedding,
            created_at=now,
            updated_at=now,
        )
        async with self.session_factory() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
        return _row_to_record(row)

    async def search(
        self,
        *,
        user_id: str,
        query: str,
        limit: int = 5,
        min_score: float | None = None,
        context: CallContext | None = None,
    ) -> list[MemoryHit]:
        query = query.strip()
        if not query:
            return []
        limit = max(1, min(limit, 50))

        if self.embedder is None:
            return await self._keyword_search(user_id, query, limit)

        vector = await self._embed(query, context)
        if vector is None:
            return await self._keyword_search(user_id, query, limit)

        async with self.session_factory() as session:
            dialect = session.bind.dialect.name if session.bind is not None else ""
            if dialect == "postgresql":
                return await self._vector_search_pg(
                    session, user_id, vector, limit, min_score
                )
            return await self._vector_search_python(
                session, user_id, vector, limit, min_score
            )

    async def _vector_search_pg(
        self,
        session: AsyncSession,
        user_id: str,
        vector: list[float],
        limit: int,
        min_score: float | None,
    ) -> list[MemoryHit]:
        # Явный тип bindparam обязателен: иначе asyncpg не сможет закодировать
        # список Python как vector в выражении embedding <=> $1.
        query_vector = bindparam(
            "query_embedding",
            vector,
            type_=MemoryRow.embedding.type,
        )
        distance = MemoryRow.embedding.op("<=>", return_type=Float)(query_vector)
        stmt = (
            select(MemoryRow, distance.label("distance"))
            .where(
                MemoryRow.user_id == as_uuid(user_id),
                MemoryRow.embedding.is_not(None),
            )
            .order_by(distance)
            .limit(limit)
        )
        rows = (await session.execute(stmt)).all()
        hits: list[MemoryHit] = []
        for row, dist in rows:
            score = 1.0 - float(dist)
            if min_score is not None and score < min_score:
                continue
            hits.append(MemoryHit(memory=_row_to_record(row), score=score))
        return hits

    async def _vector_search_python(
        self,
        session: AsyncSession,
        user_id: str,
        vector: list[float],
        limit: int,
        min_score: float | None,
    ) -> list[MemoryHit]:
        stmt = select(MemoryRow).where(
            MemoryRow.user_id == as_uuid(user_id),
            MemoryRow.embedding.is_not(None),
        )
        rows = (await session.execute(stmt)).scalars().all()
        scored = [
            (row, _cosine(vector, list(row.embedding or [])))
            for row in rows
        ]
        scored.sort(key=lambda item: item[1], reverse=True)
        hits: list[MemoryHit] = []
        for row, score in scored[:limit]:
            if min_score is not None and score < min_score:
                continue
            hits.append(MemoryHit(memory=_row_to_record(row), score=score))
        return hits

    async def _keyword_search(
        self, user_id: str, query: str, limit: int
    ) -> list[MemoryHit]:
        stmt = (
            select(MemoryRow)
            .where(
                MemoryRow.user_id == as_uuid(user_id),
                MemoryRow.content.ilike(f"%{query}%"),
            )
            .order_by(MemoryRow.updated_at.desc())
            .limit(limit)
        )
        async with self.session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [MemoryHit(memory=_row_to_record(row), score=0.5) for row in rows]

    async def get(self, memory_id: str, *, user_id: str) -> MemoryRecord | None:
        async with self.session_factory() as session:
            row = await session.get(MemoryRow, as_uuid(memory_id))
        if row is None or str(row.user_id) != str(as_uuid(user_id)):
            return None
        return _row_to_record(row)

    async def list(
        self,
        *,
        user_id: str,
        kind: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[MemoryRecord]:
        stmt = select(MemoryRow).where(MemoryRow.user_id == as_uuid(user_id))
        if kind:
            stmt = stmt.where(MemoryRow.kind == kind)
        stmt = (
            stmt.order_by(MemoryRow.updated_at.desc())
            .offset(max(0, offset))
            .limit(max(1, min(limit, 500)))
        )
        async with self.session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_row_to_record(row) for row in rows]

    async def update(
        self,
        memory_id: str,
        *,
        user_id: str,
        content: str | None = None,
        kind: str | None = None,
        metadata: dict[str, Any] | None = None,
        context: CallContext | None = None,
    ) -> MemoryRecord | None:
        async with self.session_factory() as session:
            row = await session.get(MemoryRow, as_uuid(memory_id))
            if row is None or str(row.user_id) != str(as_uuid(user_id)):
                return None
            if content is not None:
                content = content.strip()
                if not content:
                    raise ValueError("content must not be empty")
                if content != row.content:
                    row.content = content
                    row.embedding = await self._embed(content, context)
            if kind is not None:
                row.kind = kind
            if metadata is not None:
                row.meta = metadata
            row.updated_at = datetime.now(UTC)
            await session.commit()
            await session.refresh(row)
        return _row_to_record(row)

    async def delete(self, memory_id: str, *, user_id: str) -> bool:
        async with self.session_factory() as session:
            row = await session.get(MemoryRow, as_uuid(memory_id))
            if row is None or str(row.user_id) != str(as_uuid(user_id)):
                return False
            await session.delete(row)
            await session.commit()
        return True
