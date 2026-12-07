"""Единая декларативная база и правила именования ограничений.

Все таблицы участника 3 (messages, memories, context_snapshots, spend_logs)
используют этот Base. Общие таблицы users / conversations / tasks принадлежат
участнику 4 и здесь только упоминаются через внешние ключи.
"""

from __future__ import annotations

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
