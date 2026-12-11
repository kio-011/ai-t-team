"""Долговременная память: факты, предпочтения и результаты задач.

Семантический поиск: pgvector + cosine distance на PostgreSQL, чистый Python
fallback на SQLite (тесты/локальная разработка без Docker).
"""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Float, bindparam, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from memory.llm import EmbeddingClient
from memory.repository import as_uuid
from memory.schemas import CallContext, MemoryHit, MemoryRecord
from observability.tracing import set_span_attributes, span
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


# Слова, по которым искать нет смысла: вопросительные и служебные (русские и английские).
_STOPWORDS = frozenset(
    """что кто как какой какая какое какие каков где когда куда почему зачем это эти этот эта
    есть был была были будет мне меня мой моя моё мои моего тебе тебя ты вы мы они его её ему
    знаешь знаете помнишь помните скажи скажите расскажи расскажите про обо для или при без над под
    the and what who how which when where why you your are was were this that with for about tell""".split()
)
_WORD = re.compile(r"\w+", re.UNICODE)
_STEM_LENGTH = 5


def _stems(query: str) -> list[str]:
    """Основы значимых слов запроса: нижний регистр, без стоп-слов, окончания отрезаны.

    Грубое усечение до 5 букв заменяет морфологию: «шахматы», «шахматах» и «шахмат»
    дают одну основу «шахма».
    """
    result: list[str] = []
    for word in _WORD.findall(query.lower()):
        if len(word) < 3 or word in _STOPWORDS:
            continue
        stem = word[:_STEM_LENGTH]
        if stem not in result:
            result.append(stem)
    return result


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
        with span("memory.search", {"memory.limit": limit}) as search_span:
            hits = await self._search(
                user_id=user_id, query=query, limit=limit, min_score=min_score, context=context
            )
            set_span_attributes(search_span, **{"memory.hits": len(hits)})
            return hits

    async def _search(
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
                hits = await self._vector_search_pg(session, user_id, vector, limit, min_score)
            else:
                hits = await self._vector_search_python(session, user_id, vector, limit, min_score)
        return await self._with_keyword_hits(hits, user_id, query, limit)

    async def _with_keyword_hits(
        self, hits: list[MemoryHit], user_id: str, query: str, limit: int
    ) -> list[MemoryHit]:
        """Добавляет совпадения по словам: так находятся записи без вектора (сбой модели эмбеддингов)."""
        known = {hit.memory.id for hit in hits}
        extra = [
            MemoryHit(memory=hit.memory, score=hit.score * 0.5)  # ниже хороших семантических совпадений
            for hit in await self._keyword_search(user_id, query, limit)
            if hit.memory.id not in known
        ]
        merged = sorted([*hits, *extra], key=lambda hit: hit.score, reverse=True)
        return merged[:limit]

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
        """Поиск без векторов: по основам слов запроса, а не по всему вопросу целиком.

        Запись подходит, если в ней есть хотя бы одна основа; чем больше основ совпало,
        тем выше оценка. Целая фраза запроса тоже считается совпадением.
        """
        stems = _stems(query)
        conditions = [MemoryRow.content.ilike(f"%{stem}%") for stem in stems]
        conditions.append(MemoryRow.content.ilike(f"%{query}%"))
        stmt = (
            select(MemoryRow)
            .where(MemoryRow.user_id == as_uuid(user_id), or_(*conditions))
            .order_by(MemoryRow.updated_at.desc())
            .limit(500)
        )
        async with self.session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()

        scored: list[tuple[float, MemoryRow]] = []
        for row in rows:
            text = row.content.lower()
            matched = sum(1 for stem in stems if stem in text)
            ratio = matched / len(stems) if stems else 0.0
            if query.lower() in text:
                ratio = 1.0
            scored.append((0.3 + 0.6 * ratio, row))
        scored.sort(key=lambda item: item[0], reverse=True)  # при равенстве остаётся порядок «новые выше»
        return [MemoryHit(memory=_row_to_record(row), score=score) for score, row in scored[:limit]]

    async def backfill_embeddings(self, *, batch_size: int = 32) -> int:
        """Считает векторы для записей без них (созданных, пока эмбеддинги были выключены).

        Возвращает число обработанных записей. Без модели эмбеддингов ничего не делает.
        """
        if self.embedder is None:
            return 0
        done, offset, page = 0, 0, 200
        while True:
            async with self.session_factory() as session:
                rows = (
                    await session.execute(
                        select(MemoryRow).order_by(MemoryRow.created_at).offset(offset).limit(page)
                    )
                ).scalars().all()
                if not rows:
                    return done
                # Пустое значение проверяем в Python: в SQLite None хранится как JSON null, а не NULL.
                missing = [row for row in rows if not row.embedding]
                for start in range(0, len(missing), batch_size):
                    chunk = missing[start : start + batch_size]
                    vectors = await self.embedder.embed([row.content for row in chunk], context=None)
                    if len(vectors) != len(chunk):
                        return done
                    for row, vector in zip(chunk, vectors, strict=True):
                        row.embedding = vector
                    done += len(chunk)
                await session.commit()
            if len(rows) < page:
                return done
            offset += page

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
