"""Целостность Compose-стека: то, что ломало запуск «с нуля»."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _compose():
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]


def _database(url: str) -> str:
    return re.sub(r"\$\{[A-Z_]+:-([^}]*)\}", r"\1", url).rsplit("/", 1)[-1]


def test_litellm_uses_its_own_database_created_at_postgres_init():
    services = _compose()
    litellm_db = _database(services["litellm"]["environment"]["DATABASE_URL"])
    app_db = _database(services["web"]["environment"]["DATABASE_URL"])
    assert litellm_db == "litellm" and litellm_db != app_db
    init = (ROOT / "deploy/postgres/init.sql").read_text(encoding="utf-8")
    assert f"CREATE DATABASE {litellm_db};" in init


def test_tool_call_ids_can_be_longer_than_128_characters_and_are_not_indexed():
    """Gemini 3 кладёт подпись размышления в идентификатор вызова (сотни и тысячи символов)."""
    import sqlalchemy as sa

    import storage.models as models

    column = models.MessageRow.__table__.c.tool_call_id
    assert isinstance(column.type, sa.Text)
    assert not column.index


def test_migration_widening_tool_call_id_is_the_head_of_the_p3_chain():
    text = (ROOT / "storage/migrations/versions/20261207_0003_tool_call_id_text.py").read_text(
        encoding="utf-8"
    )
    assert 'down_revision: str | None = "p3_0002_runtime"' in text
    assert "drop_index" in text and "sa.Text()" in text
