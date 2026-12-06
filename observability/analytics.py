"""Аналитика расходов для дашборда (PostgreSQL spend_logs)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from storage.models import SpendLogRow


def _since(days: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=days)


async def spend_summary(
    session_factory: async_sessionmaker[AsyncSession], *, days: int = 7
) -> dict[str, float]:
    since = _since(days)
    stmt = select(
        func.count(SpendLogRow.id),
        func.coalesce(func.sum(SpendLogRow.prompt_tokens), 0),
        func.coalesce(func.sum(SpendLogRow.completion_tokens), 0),
        func.coalesce(func.sum(SpendLogRow.total_tokens), 0),
        func.coalesce(func.sum(SpendLogRow.cost_usd), 0),
        func.coalesce(
            func.sum(case((SpendLogRow.status != "ok", 1), else_=0)),
            0,
        ),
    ).where(SpendLogRow.created_at >= since)
    async with session_factory() as session:
        row = (await session.execute(stmt)).one()
    return {
        "requests": float(row[0] or 0),
        "prompt_tokens": float(row[1] or 0),
        "completion_tokens": float(row[2] or 0),
        "total_tokens": float(row[3] or 0),
        "cost_usd": float(row[4] or 0),
        "errors": float(row[5] or 0),
    }


async def spend_by_day(
    session_factory: async_sessionmaker[AsyncSession], *, days: int = 14
) -> list[dict[str, Any]]:
    day = func.date(SpendLogRow.created_at)
    stmt = (
        select(
            day.label("day"),
            func.count(SpendLogRow.id).label("requests"),
            func.coalesce(func.sum(SpendLogRow.total_tokens), 0).label("tokens"),
            func.coalesce(func.sum(SpendLogRow.cost_usd), 0).label("cost_usd"),
        )
        .where(SpendLogRow.created_at >= _since(days))
        .group_by(day)
        .order_by(day)
    )
    async with session_factory() as session:
        rows = (await session.execute(stmt)).all()
    return [
        {
            "day": str(row.day),
            "requests": int(row.requests),
            "tokens": int(row.tokens),
            "cost_usd": float(row.cost_usd),
        }
        for row in rows
    ]


async def spend_by_model(
    session_factory: async_sessionmaker[AsyncSession], *, days: int = 7
) -> list[dict[str, Any]]:
    stmt = (
        select(
            SpendLogRow.model,
            func.count(SpendLogRow.id).label("requests"),
            func.coalesce(func.sum(SpendLogRow.total_tokens), 0).label("tokens"),
            func.coalesce(func.sum(SpendLogRow.cost_usd), 0).label("cost_usd"),
        )
        .where(SpendLogRow.created_at >= _since(days))
        .group_by(SpendLogRow.model)
        .order_by(func.sum(SpendLogRow.cost_usd).desc())
    )
    async with session_factory() as session:
        rows = (await session.execute(stmt)).all()
    return [
        {
            "model": row.model,
            "requests": int(row.requests),
            "tokens": int(row.tokens),
            "cost_usd": float(row.cost_usd),
        }
        for row in rows
    ]


async def recent_errors(
    session_factory: async_sessionmaker[AsyncSession], *, limit: int = 50
) -> list[dict[str, Any]]:
    stmt = (
        select(SpendLogRow)
        .where(SpendLogRow.status != "ok")
        .order_by(SpendLogRow.created_at.desc())
        .limit(limit)
    )
    async with session_factory() as session:
        rows = (await session.execute(stmt)).scalars().all()
    return [
        {
            "created_at": row.created_at.isoformat(),
            "model": row.model,
            "status": row.status,
            "error_code": row.error_code,
            "trace_id": row.trace_id,
        }
        for row in rows
    ]
