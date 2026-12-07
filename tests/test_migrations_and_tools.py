import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from integrations.participant4_tools import Participant4Tools


def test_production_migration_roundtrip(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    url = f"sqlite:///{tmp_path / 'migrated.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "api" / "migrations"))
    command.upgrade(config, "head")
    engine = create_engine(url)
    tables = inspect(engine).get_table_names()
    assert "interface_users" in tables and "interface_reminders" in tables
    assert {"users", "conversations", "tasks", "messages", "memories", "spend_logs", "workspace_files", "user_leases"} <= set(tables)
    assert "interface_dev_records" not in tables
    command.downgrade(config, "base")
    assert "interface_users" not in inspect(engine).get_table_names()
    engine.dispose()


def test_tools_use_trusted_context_not_model_identity():
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=[{"text": "test"}])
    async def run():
        tools = Participant4Tools("http://interface", "internal-key")
        await tools.client.aclose()
        tools.client = httpx.AsyncClient(base_url="http://interface", headers={"Authorization": "Bearer internal-key"}, transport=httpx.MockTransport(handler))
        user_id = str(uuid4())
        result = await tools.execute("reminders_list", {}, user_id=user_id)
        assert result["ok"] and json.loads(result["content"])[0]["text"] == "test"
        assert str(user_id) in requests[0].url.path
        invalid = await tools.execute("reminders_create", {"user_id": str(uuid4())}, user_id=user_id)
        assert invalid["error_code"] == "invalid_args" and len(requests) == 1
        await tools.close()
    asyncio.run(run())
