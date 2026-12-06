"""Dev-bootstrap общих таблиц участника 4.

Нужен только для локального запуска памяти без Backend API. В общем проекте
таблицы users / conversations / tasks создаёт Alembic участника 4, а этот
скрипт не используется.

Запуск:
    python -m storage.dev_bootstrap
"""

from __future__ import annotations

import asyncio
import os

from sqlalchemy import Column, MetaData, Table, Uuid, text
from sqlalchemy.ext.asyncio import create_async_engine

shared_metadata = MetaData()

# Минимальные заглушки. Реальная схема - у участника 4.
Table("users", shared_metadata, Column("id", Uuid, primary_key=True))
Table("conversations", shared_metadata, Column("id", Uuid, primary_key=True))
Table("tasks", shared_metadata, Column("id", Uuid, primary_key=True))


async def bootstrap(url: str | None = None) -> None:
    url = url or os.getenv(
        "NEMO_DATABASE_URL",
        "postgresql+asyncpg://nemo:nemo@localhost:5432/nemo",
    )
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(shared_metadata.create_all)
    await engine.dispose()


def main() -> None:
    asyncio.run(bootstrap())


if __name__ == "__main__":
    main()
