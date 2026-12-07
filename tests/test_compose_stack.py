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
