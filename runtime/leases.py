"""Per-user lease: один активный task на пользователя.

Таблица user_leases - источник истины для сериализации. На PostgreSQL
используется атомарный INSERT ... ON CONFLICT, на SQLite - транзакционный
fallback для тестов.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from runtime.errors import InvalidUserId
from runtime.schemas import UserLease
from storage.models import UserLeaseRow


def _as_uuid(value: str | uuid.UUID) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise InvalidUserId(f"Некорректный user_id: {value!r}") from exc


def _as_aware(value: datetime) -> datetime:
    """SQLite возвращает naive datetime; приводим к UTC-aware."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _row_to_lease(row: UserLeaseRow) -> UserLease:
    return UserLease(
        user_id=str(row.user_id),
        task_id=str(row.task_id),
        acquired_at=_as_aware(row.acquired_at),
        lease_until=_as_aware(row.lease_until),
        metadata=dict(row.meta or {}),
    )


class LeaseManager:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        default_ttl_seconds: int = 900,
    ) -> None:
        self.session_factory = session_factory
        self.default_ttl_seconds = max(30, default_ttl_seconds)

    async def acquire(
        self,
        user_id: str,
        task_id: str,
        *,
        ttl_seconds: int | None = None,
        metadata: dict | None = None,
    ) -> UserLease | None:
        uid = _as_uuid(user_id)
        tid = _as_uuid(task_id)
        now = datetime.now(UTC)
        ttl = max(30, ttl_seconds or self.default_ttl_seconds)
        lease_until = now + timedelta(seconds=ttl)
        meta = metadata or {}

        async with self.session_factory() as session:
            dialect = session.bind.dialect.name if session.bind is not None else ""
            if dialect == "postgresql":
                stmt = (
                    pg_insert(UserLeaseRow)
                    .values(
                        user_id=uid,
                        task_id=tid,
                        acquired_at=now,
                        lease_until=lease_until,
                        meta=meta,
                    )
                    .on_conflict_do_update(
                        index_elements=[UserLeaseRow.user_id],
                        set_={
                            "task_id": tid,
                            "acquired_at": now,
                            "lease_until": lease_until,
                            "metadata": meta,
                        },
                        where=or_(
                            UserLeaseRow.lease_until < now,
                            UserLeaseRow.task_id == tid,
                        ),
                    )
                    .returning(UserLeaseRow)
                )
                row = (await session.execute(stmt)).scalars().first()
                await session.commit()
                return _row_to_lease(row) if row else None

            # SQLite / другие диалекты: одна транзакция, best-effort.
            row = (
                await session.execute(
                    select(UserLeaseRow)
                    .where(UserLeaseRow.user_id == uid)
                    .with_for_update()
                )
            ).scalars().first()
            if row is None:
                row = UserLeaseRow(
                    user_id=uid,
                    task_id=tid,
                    acquired_at=now,
                    lease_until=lease_until,
                    meta=meta,
                )
                session.add(row)
            elif _as_aware(row.lease_until) < now or row.task_id == tid:
                row.task_id = tid
                row.acquired_at = now
                row.lease_until = lease_until
                row.meta = meta
            else:
                await session.rollback()
                return None
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                return None
            await session.refresh(row)
            return _row_to_lease(row)

    async def renew(
        self, user_id: str, task_id: str, *, ttl_seconds: int | None = None
    ) -> UserLease | None:
        uid = _as_uuid(user_id)
        tid = _as_uuid(task_id)
        now = datetime.now(UTC)
        ttl = max(30, ttl_seconds or self.default_ttl_seconds)
        stmt = (
            update(UserLeaseRow)
            .where(UserLeaseRow.user_id == uid, UserLeaseRow.task_id == tid)
            .values(lease_until=now + timedelta(seconds=ttl))
            .returning(UserLeaseRow)
        )
        async with self.session_factory() as session:
            row = (await session.execute(stmt)).scalars().first()
            await session.commit()
        return _row_to_lease(row) if row else None

    async def release(self, user_id: str, task_id: str) -> bool:
        uid = _as_uuid(user_id)
        tid = _as_uuid(task_id)
        async with self.session_factory() as session:
            result = await session.execute(
                delete(UserLeaseRow).where(
                    UserLeaseRow.user_id == uid,
                    UserLeaseRow.task_id == tid,
                )
            )
            await session.commit()
            return bool(result.rowcount)

    async def get(self, user_id: str) -> UserLease | None:
        uid = _as_uuid(user_id)
        async with self.session_factory() as session:
            row = await session.get(UserLeaseRow, uid)
        return _row_to_lease(row) if row else None

    async def cleanup_expired(self) -> int:
        now = datetime.now(UTC)
        async with self.session_factory() as session:
            result = await session.execute(
                delete(UserLeaseRow).where(UserLeaseRow.lease_until < now)
            )
            await session.commit()
            return int(result.rowcount or 0)
