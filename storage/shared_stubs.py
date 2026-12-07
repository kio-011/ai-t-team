"""Минимальные заглушки общих таблиц П4 для dev/скриптов.

Нужны, чтобы SQLAlchemy мог разрешить внешние ключи messages/memories/
workspace_files -> users/conversations/tasks, когда модели П4 ещё не подключены.
В общем приложении вместо этого импортируются реальные модели П4.
"""

from __future__ import annotations

from sqlalchemy import Column, Table, Uuid

from storage.base import Base

_SHARED_TABLES = ("users", "conversations", "tasks")


def register_shared_stubs() -> None:
    for name in _SHARED_TABLES:
        if name not in Base.metadata.tables:
            Table(name, Base.metadata, Column("id", Uuid, primary_key=True))
