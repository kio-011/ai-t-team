"""Слой хранения Бурмалды: БД, ORM-модели и миграции (участник 3)."""

from storage.base import Base
from storage.database import Database

__all__ = ["Base", "Database"]
