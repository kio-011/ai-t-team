"""Настоящая запись tool-сообщения с очень длинным идентификатором вызова (нужен PostgreSQL)."""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import storage.models  # noqa: F401
from storage.base import Base
from storage.models import MessageRow

URL = os.getenv("NEMO_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not URL, reason="NEMO_TEST_POSTGRES_URL is not set")


async def test_message_with_a_signature_sized_tool_call_id_is_stored():
    engine = create_async_engine(URL)
    suffix = uuid.uuid4().hex[:8]
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        for name in ("users", "conversations", "tasks"):
            await conn.execute(text(f"CREATE TABLE IF NOT EXISTS {name} (id UUID PRIMARY KEY)"))
        # таблица могла остаться от прошлых запусков со старой схемой (VARCHAR(128))
        await conn.execute(text("DROP TABLE IF EXISTS messages CASCADE"))
        await conn.run_sync(Base.metadata.create_all)
    user, chat = uuid.uuid4(), uuid.uuid4()
    async with engine.begin() as conn:
        await conn.execute(text("INSERT INTO users (id) VALUES (:i)"), {"i": user})
        await conn.execute(text("INSERT INTO conversations (id) VALUES (:i)"), {"i": chat})
    long_id = "call_" + "A" * 6000  # заведомо больше 128 символов и больше предела B-tree индекса
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add(
            MessageRow(
                id=uuid.uuid4(), user_id=user, conversation_id=chat, role="tool",
                content="{}", tool_call_id=long_id,
            )
        )
        await session.commit()
        stored = (await session.execute(text("SELECT tool_call_id FROM messages WHERE user_id=:u"), {"u": user})).scalar_one()
    assert stored == long_id
    await engine.dispose()
    assert suffix  # уникальность запуска
