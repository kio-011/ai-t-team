"""Кросс-диалектные типы: JSONB/JSON и pgvector/JSON.

На PostgreSQL используется настоящий pgvector и JSONB, на SQLite (юнит-тесты и
локальная разработка без Docker) - JSON. Это позволяет гонять тесты памяти без
поднятой базы, сохраняя ту же ORM-модель.
"""

from __future__ import annotations

import os
from typing import Any

from sqlalchemy import JSON
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import TypeDecorator

# Размерность embedding-модели фиксируется на уровне схемы.
# Менять только вместе с миграцией pgvector (см. docs/contract-p3.md).
EMBEDDING_DIM = int(os.getenv("NEMO_EMBEDDING_DIM", "768"))

JSONType = JSON().with_variant(JSONB(), "postgresql")


class VectorType(TypeDecorator):
    """vector(N) на PostgreSQL, JSON-массив на остальных диалектах."""

    impl = JSON
    cache_ok = True

    def __init__(self, dim: int = EMBEDDING_DIM) -> None:
        super().__init__()
        self.dim = dim

    def load_dialect_impl(self, dialect: Any):
        if dialect.name == "postgresql":
            from pgvector.sqlalchemy import Vector

            return dialect.type_descriptor(Vector(self.dim))
        return dialect.type_descriptor(JSON())

    def process_bind_param(self, value: Any, dialect: Any):
        if value is None:
            return None
        return [float(x) for x in value]

    def process_result_value(self, value: Any, dialect: Any):
        if value is None:
            return None
        return [float(x) for x in value]
