"""Real P1 agent + P3 memory/runtime + P4 API; only the model HTTP endpoint is simulated."""
import asyncio
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from agent_core.litellm import LiteLLMClient, LiteLLMConfig
from api.config import Settings
from api.db import database
from api.integrated import IntegratedGateway
from api.main import create_app
from memory.config import Settings as MemorySettings
from storage.models import MessageRow, SpendLogRow

HEADERS = {"X-Nemo-Client": "1"}
PASSWORD = "test-strong-password"


def register(client, name="stack-user"):
    response = client.post("/api/v1/auth/register", json={"username": name, "password": PASSWORD})
    assert response.status_code == 201, response.text
    return response.json()


def wait_task(client, task_id):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        response = client.get("/api/v1/tasks/" + task_id)
        assert response.status_code == 200, response.text
        task = response.json()
        if task["status"] not in ("queued", "running"):
            return task
        time.sleep(.03)
    pytest.fail("Agent task did not finish")


def stack(tmp_path, monkeypatch, handler):
    monkeypatch.chdir(tmp_path)
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'app.db'}", dev_mode=True, backend="integrated")
    engine, sessions = database(settings.database_url)
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    llm = LiteLLMClient(http, LiteLLMConfig("http://llm-gateway/v1", "integration-model", max_retries=0))
    gateway = IntegratedGateway(settings, sessions, llm=llm, http_client=http,
        memory_settings=MemorySettings(database_url=settings.database_url,
            workspace_root=str(tmp_path / "workspaces"), _env_file=None))
    async def no_docker():
        return False
    # A unit integration stack never probes the host Docker daemon.
    monkeypatch.setattr(gateway.runtime.sandbox, "health", no_docker)
    return create_app(settings, gateway=gateway), gateway, engine


def test_complete_web_cli_memory_and_files_roundtrip(tmp_path, monkeypatch):
    requests = []
    def model(request):
        import json
        payload = json.loads(request.content)
        requests.append(payload)
        last = next(m["content"] for m in reversed(payload["messages"]) if m["role"] == "user")
        return httpx.Response(200, json={"model": "integration-model", "choices": [{"message": {
            "role": "assistant", "content": "Ответ: " + last}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25}})
    app, gateway, engine = stack(tmp_path, monkeypatch, model)
    with TestClient(app, headers=HEADERS) as client:
        user = register(client)
        chat = client.post("/api/v1/conversations", json={"title": "Общий чат"}).json()["id"]
        task = client.post(f"/api/v1/conversations/{chat}/messages", json={"message": "Привет с сайта"}).json()
        assert wait_task(client, task["task_id"])["result"] == "Ответ: Привет с сайта"
        code = client.post("/api/v1/auth/cli/pair-code").json()["code"]
        token = client.post("/api/v1/auth/cli/pair", json={"code": code}).json()["access_token"]
        cli_headers = {**HEADERS, "Authorization": "Bearer " + token}
        task = client.post(f"/api/v1/conversations/{chat}/messages", headers=cli_headers,
                           json={"message": "Продолжаю из CLI"}).json()
        assert wait_task(client, task["task_id"])["source"] == "cli"
        messages = client.get(f"/api/v1/conversations/{chat}/messages").json()
        assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant"]
        assert requests[-1]["messages"][-2]["content"] == "Ответ: Привет с сайта"
        assert client.post("/api/v1/files", files={"file": ("AGENTS.md", b"# Project rules")}).status_code == 201
        assert client.get("/api/v1/files").json()[0]["name"] == "AGENTS.md"
        assert (tmp_path / "workspaces" / user["id"] / "AGENTS.md").read_bytes() == b"# Project rules"
        async def counts():
            async with gateway.db.session() as db:
                return await db.scalar(select(func.count()).select_from(MessageRow)), await db.scalar(select(func.count()).select_from(SpendLogRow))
        assert client.portal.call(counts) == (4, 2)
        client.post("/api/v1/auth/logout")
        register(client, "other-user")
        assert client.get(f"/api/v1/conversations/{chat}/messages").status_code == 404
        assert client.get("/api/v1/files").json() == []
    engine.dispose()


def test_cancel_blocks_late_result_and_releases_user_slot(tmp_path, monkeypatch):
    async def model(request):
        import json
        text = json.loads(request.content)["messages"][-1]["content"]
        if text == "slow":
            await asyncio.sleep(30)
        return httpx.Response(200, json={"model": "integration-model", "choices": [{"message": {
            "role": "assistant", "content": "Готово"}}]})
    app, gateway, engine = stack(tmp_path, monkeypatch, model)
    with TestClient(app, headers=HEADERS) as client:
        register(client)
        chat = client.post("/api/v1/conversations", json={}).json()["id"]
        first = client.post(f"/api/v1/conversations/{chat}/messages", json={"message": "slow"}).json()["task_id"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if client.get(f"/api/v1/tasks/{first}").json()["status"] == "running":
                break
            time.sleep(.03)
        assert client.post(f"/api/v1/tasks/{first}/cancel").json()["status"] == "cancelled"
        second = client.post(f"/api/v1/conversations/{chat}/messages", json={"message": "next"}).json()["task_id"]
        assert wait_task(client, second)["status"] == "completed"
        assert client.get(f"/api/v1/tasks/{first}").json()["status"] == "cancelled"
        messages = client.get(f"/api/v1/conversations/{chat}/messages").json()
        assert len([m for m in messages if m["role"] == "assistant"]) == 1
    engine.dispose()


def test_legacy_history_and_pins_migrate_without_replaying_old_tasks(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'app.db'}", dev_mode=True)
    with TestClient(create_app(settings), headers=HEADERS) as client:
        register(client)
        chat = client.post("/api/v1/conversations", json={"title": "Старый чат"}).json()["id"]
        task_id = client.post(f"/api/v1/conversations/{chat}/messages", json={"message": "Старая история"}).json()["task_id"]
        client.patch(f"/api/v1/conversations/{chat}/pin", json={"pinned": True})
    def no_model(request):
        pytest.fail("Legacy pending tasks must not be replayed")
    app, _, engine = stack(tmp_path, monkeypatch, no_model)
    with TestClient(app, headers=HEADERS) as client:
        client.post("/api/v1/auth/login", json={"username": "stack-user", "password": PASSWORD})
        assert client.get("/api/v1/conversations").json()[0]["id"] == chat
        assert client.get("/api/v1/conversations").json()[0]["pinned"] is True
        assert client.get(f"/api/v1/conversations/{chat}/messages").json()[0]["content"] == "Старая история"
        assert client.get(f"/api/v1/tasks/{task_id}").json()["status"] == "cancelled"
    engine.dispose()


def test_agent_tools_write_real_reminders_and_long_term_memory(tmp_path, monkeypatch):
    import json
    from datetime import UTC, datetime, timedelta

    requests = []
    due = (datetime.now(UTC) + timedelta(days=1)).isoformat()

    def model(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            calls = [("reminders_create", {"text": "Проверить Nemo", "due_at": due, "timezone": "Europe/Moscow"}),
                     ("memory_remember", {"content": "Любимый цвет — синий"}),
                     ("external_calendar_list_events", {})]
            message = {"role": "assistant", "tool_calls": [
                {"id": str(i), "type": "function", "function": {"name": name,
                    "arguments": json.dumps(arguments)}} for i, (name, arguments) in enumerate(calls)]}
        else:
            message = {"role": "assistant", "content": "Сохранено"}
        return httpx.Response(200, json={"model": "integration-model", "choices": [{"message": message}]})

    app, gateway, engine = stack(tmp_path, monkeypatch, model)
    with TestClient(app, headers=HEADERS) as client:
        register(client)
        chat = client.post("/api/v1/conversations", json={}).json()["id"]
        task = client.post(f"/api/v1/conversations/{chat}/messages", json={"message": "Запомни цвет и создай напоминание"}).json()
        assert wait_task(client, task["task_id"])["status"] == "completed"
        assert client.get("/api/v1/reminders").json()[0]["text"] == "Проверить Nemo"
        tools = [m for m in requests[1]["messages"] if m["role"] == "tool"]
        assert len(tools) == 3
        assert [m["tool_call_id"] for m in tools] == ["0", "1", "2"]
        assert "calendar_not_configured" in tools[-1]["content"]
        other_chat = client.post("/api/v1/conversations", json={}).json()["id"]
        task = client.post(f"/api/v1/conversations/{other_chat}/messages", json={"message": "синий"}).json()
        assert wait_task(client, task["task_id"])["status"] == "completed"
        assert "Любимый цвет — синий" in requests[-1]["messages"][0]["content"]
    engine.dispose()


def test_queued_inputs_are_serialized_without_entering_previous_context(tmp_path, monkeypatch):
    import json
    requests = []

    async def model(request):
        payload = json.loads(request.content)
        requests.append(payload)
        await asyncio.sleep(.15)
        return httpx.Response(200, json={"model": "integration-model", "choices": [{"message": {
            "role": "assistant", "content": "answer"}}]})

    app, _, engine = stack(tmp_path, monkeypatch, model)
    with TestClient(app, headers=HEADERS) as client:
        register(client)
        chat = client.post("/api/v1/conversations", json={}).json()["id"]
        tasks = [client.post(f"/api/v1/conversations/{chat}/messages", json={"message": text}).json()
                 for text in ("first", "second")]
        for task in tasks:
            assert wait_task(client, task["task_id"])["status"] == "completed"
        assert [m["content"] for m in requests[0]["messages"] if m["role"] == "user"] == ["first"]
        assert [m["role"] for m in requests[1]["messages"]] == ["system", "user", "assistant", "user"]
    engine.dispose()


def test_chat_activity_includes_pending_input_and_assistant_reply(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta
    from uuid import UUID

    from api.shared import Conversation, Task

    app, gateway, engine = stack(tmp_path, monkeypatch, lambda request: pytest.fail("No agent in web role"))
    gateway.settings.role = "web"
    base = datetime(2026, 12, 7, tzinfo=UTC)
    with TestClient(app, headers=HEADERS) as client:
        user = register(client)
        older = client.post("/api/v1/conversations", json={"title": "Старый"}).json()["id"]
        newer = client.post("/api/v1/conversations", json={"title": "Новый"}).json()["id"]
        task = client.post(f"/api/v1/conversations/{older}/messages", json={"message": "Продолжим"}).json()

        async def dates():
            async with gateway.db.session() as db:
                (await db.get(Conversation, UUID(older))).created_at = base
                (await db.get(Conversation, UUID(newer))).created_at = base + timedelta(hours=1)
                (await db.get(Task, UUID(task["task_id"]))).created_at = base + timedelta(hours=2)
        client.portal.call(dates)
        chats = client.get("/api/v1/conversations").json()
        assert [c["id"] for c in chats] == [newer, older]
        assert datetime.fromisoformat(chats[-1]["last_message_at"]) == base + timedelta(hours=2)
        async def reply():
            await gateway.memory.short_term.add_message(user_id=user["id"],
                conversation_id=newer, role="assistant", content="Поздний ответ", created_at=base + timedelta(hours=3))
        client.portal.call(reply)
        chats = client.get("/api/v1/conversations").json()
        assert [c["id"] for c in chats] == [older, newer]
        assert datetime.fromisoformat(chats[-1]["last_message_at"]) == base + timedelta(hours=3)
    engine.dispose()


def test_uploaded_attachments_persist_and_reach_agent_context(tmp_path, monkeypatch):
    import json
    requests = []

    def model(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"model": "integration-model", "choices": [{"message": {
            "role": "assistant", "content": "Вижу файл"}}]})

    app, _, engine = stack(tmp_path, monkeypatch, model)
    with TestClient(app, headers=HEADERS) as client:
        register(client)
        uploaded = client.post("/api/v1/files", files={"file": ("notes.txt", b"hello")}).json()
        chat = client.post("/api/v1/conversations", json={}).json()["id"]
        task = client.post(f"/api/v1/conversations/{chat}/messages", json={"file_ids": [uploaded["id"]]}).json()
        assert wait_task(client, task["task_id"])["status"] == "completed"
        messages = client.get(f"/api/v1/conversations/{chat}/messages").json()
        assert messages[0]["content"] == ""
        assert messages[0]["attachments"] == [{"id": uploaded["id"], "name": "notes.txt", "size": 5}]
        assert "notes.txt" in requests[0]["messages"][0]["content"]
        client.post("/api/v1/auth/logout")
        register(client, "other-attachments-user")
        other = client.post("/api/v1/conversations", json={}).json()["id"]
        denied = client.post(f"/api/v1/conversations/{other}/messages", json={"message": "read", "file_ids": [uploaded["id"]]})
        assert denied.status_code == 404
    engine.dispose()


def test_dev_database_adds_attachments_to_existing_task_table(tmp_path, monkeypatch):
    from sqlalchemy import inspect

    from storage.base import Base

    app, gateway, engine = stack(tmp_path, monkeypatch, lambda _: pytest.fail("No model request expected"))
    gateway.settings.role = "web"
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE tasks DROP COLUMN attachments")
    assert "attachments" not in {column["name"] for column in inspect(engine).get_columns("tasks")}
    with TestClient(app, headers=HEADERS):
        assert "attachments" in {column["name"] for column in inspect(engine).get_columns("tasks")}
    engine.dispose()
