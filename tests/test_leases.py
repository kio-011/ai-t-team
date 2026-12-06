from __future__ import annotations

import uuid

import pytest
from sqlalchemy import update

from runtime.errors import InvalidUserId
from runtime.leases import LeaseManager
from storage.models import UserLeaseRow


async def test_lease_serializes_one_user(session_factory, ids):
    manager = LeaseManager(session_factory, default_ttl_seconds=60)
    user = ids["user_id"]
    task_a = str(uuid.uuid4())
    task_b = str(uuid.uuid4())

    lease = await manager.acquire(user, task_a)
    assert lease is not None
    assert lease.task_id == task_a
    assert lease.lease_until > lease.acquired_at

    assert await manager.acquire(user, task_b) is None
    same = await manager.acquire(user, task_a)
    assert same is not None
    assert same.task_id == task_a

    other = await manager.acquire(str(uuid.uuid4()), task_b)
    assert other is not None


async def test_release_and_reacquire(session_factory, ids):
    manager = LeaseManager(session_factory)
    user = ids["user_id"]
    task_a = str(uuid.uuid4())
    task_b = str(uuid.uuid4())

    assert await manager.acquire(user, task_a) is not None
    assert await manager.renew(user, task_a, ttl_seconds=60) is not None
    assert await manager.release(user, task_a) is True
    assert await manager.get(user) is None
    assert await manager.acquire(user, task_b) is not None

    assert await manager.release(user, task_a) is False


async def test_expired_lease_can_be_taken(session_factory, ids):
    manager = LeaseManager(session_factory)
    user = ids["user_id"]
    task_a = str(uuid.uuid4())
    task_b = str(uuid.uuid4())
    assert await manager.acquire(user, task_a) is not None

    async with session_factory() as session:
        await session.execute(
            update(UserLeaseRow)
            .where(UserLeaseRow.user_id == uuid.UUID(user))
            .values(lease_until=UserLeaseRow.acquired_at)
        )
        await session.commit()

    assert await manager.acquire(user, task_b) is not None
    assert (await manager.get(user)).task_id == task_b  # type: ignore[union-attr]


async def test_cleanup_expired(session_factory, ids):
    manager = LeaseManager(session_factory)
    user = ids["user_id"]
    task = str(uuid.uuid4())
    assert await manager.acquire(user, task) is not None

    async with session_factory() as session:
        await session.execute(
            update(UserLeaseRow)
            .where(UserLeaseRow.user_id == uuid.UUID(user))
            .values(lease_until=UserLeaseRow.acquired_at)
        )
        await session.commit()

    assert await manager.cleanup_expired() >= 1
    assert await manager.get(user) is None


async def test_invalid_user_id(session_factory):
    manager = LeaseManager(session_factory)
    with pytest.raises(InvalidUserId):
        await manager.acquire("not-a-uuid", str(uuid.uuid4()))
