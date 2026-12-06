from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import storage.models  # noqa: F401
from memory.long_term import LongTermMemory
from storage.base import Base
from tests.conftest import FakeEmbedder

URL = os.getenv("NEMO_TEST_POSTGRES_URL")

pytestmark = pytest.mark.skipif(
    not URL, reason="NEMO_TEST_POSTGRES_URL is not set"
)


async def _prepare(engine) -> None:
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.execute(text("CREATE TABLE IF NOT EXISTS users (id UUID PRIMARY KEY)"))
        await conn.execute(
            text("CREATE TABLE IF NOT EXISTS conversations (id UUID PRIMARY KEY)")
        )
        await conn.execute(text("CREATE TABLE IF NOT EXISTS tasks (id UUID PRIMARY KEY)"))
        await conn.run_sync(Base.metadata.create_all)


async def test_pgvector_search_survives_restart():
    assert URL is not None
    user_id = str(uuid.uuid4())

    engine = create_async_engine(URL)
    await _prepare(engine)
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO users (id) VALUES (:id)"), {"id": user_id}
        )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    memory = LongTermMemory(session_factory, embedder=FakeEmbedder())
    record = await memory.add(
        user_id=user_id,
        content="Пользователь пишет код на Python",
        kind="fact",
    )
    hits = await memory.search(user_id=user_id, query="python", limit=1)
    assert hits and hits[0].memory.id == record.id
    assert hits[0].score > 0.9
    await engine.dispose()

    engine = create_async_engine(URL)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    memory = LongTermMemory(session_factory, embedder=FakeEmbedder())
    hits = await memory.search(user_id=user_id, query="python", limit=1)
    assert hits and hits[0].memory.id == record.id

    assert await memory.delete(record.id, user_id=user_id) is True
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
    await engine.dispose()
