from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import storage.models  # noqa: F401
from runtime.leases import LeaseManager
from runtime.workspace import WorkspaceManager
from storage.base import Base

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


async def test_pg_workspace_isolation_and_lease(tmp_path):
    assert URL is not None
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())

    engine = create_async_engine(URL)
    await _prepare(engine)
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO users (id) VALUES (:id)"), [{"id": user_a}, {"id": user_b}]
        )

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    workspace = WorkspaceManager(
        session_factory,
        tmp_path / "workspaces",
        quota_bytes=1000,
    )

    file_a = await workspace.write_text(user_id=user_a, path="notes/a.txt", content="A")
    file_b = await workspace.write_text(user_id=user_b, path="notes/a.txt", content="B")
    assert file_a.user_id == user_a
    assert file_b.user_id == user_b
    assert await workspace.read_text(user_id=user_a, path="notes/a.txt") == "A"
    assert await workspace.read_text(user_id=user_b, path="notes/a.txt") == "B"
    assert await workspace.usage_bytes(user_a) == 1
    assert len(await workspace.list_files(user_id=user_a)) == 1

    lease = LeaseManager(session_factory, default_ttl_seconds=60)
    task_a = str(uuid.uuid4())
    task_b = str(uuid.uuid4())
    assert await lease.acquire(user_a, task_a) is not None
    assert await lease.acquire(user_a, task_b) is None
    assert await lease.acquire(user_b, task_b) is not None
    assert await lease.release(user_a, task_a) is True
    assert await lease.acquire(user_a, task_b) is not None

    await workspace.cleanup(user_a)
    await workspace.cleanup(user_b)
    await lease.release(user_a, task_b)
    await lease.release(user_b, task_b)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM users WHERE id = :id"), [{"id": user_a}, {"id": user_b}])
    await engine.dispose()
