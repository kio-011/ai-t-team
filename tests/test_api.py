import asyncio
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select

from api.config import Settings
from api.db import Connection, Reminder, Session, now
from api.gateway import RemoteGateway
from api.main import create_app
from api.reminders import deliver_due

HEADERS = {"X-Nemo-Client": "1"}
PASSWORD = "a-valid-password-123"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'test.db'}", dev_mode=True,
                        encryption_key=Fernet.generate_key().decode(), google_client_id="test-client",
                        google_client_secret="test-secret", internal_key="internal-service-key")
    return create_app(settings)


@pytest.fixture
def client(app):
    with TestClient(app, headers=HEADERS) as client:
        yield client


def register(client, name="alice"):
    response = client.post("/api/v1/auth/register", json={"username": name, "password": PASSWORD})
    assert response.status_code == 201, response.text
    return response.json()


def conversation(client):
    return client.post("/api/v1/conversations", json={"title": "Мой проект"}).json()["id"]


def test_local_chat_order_uses_latest_message_after_reload(client, monkeypatch):
    register(client)
    clock = iter((100, 200, 300))
    monkeypatch.setattr("api.gateway.now", lambda: next(clock))
    older, newer = conversation(client), conversation(client)
    response = client.post(f"/api/v1/conversations/{older}/messages", json={"message": "Новое сообщение"})
    assert response.status_code == 202
    chats = client.get("/api/v1/conversations").json()
    assert [chat["id"] for chat in chats] == [newer, older]
    assert chats[-1]["last_message_at"] == 300


def test_local_file_only_message_keeps_attachment_card_data(client):
    register(client)
    file = client.post("/api/v1/files", files={"file": ("plain.txt", b"hello")}).json()
    chat = conversation(client)
    response = client.post(f"/api/v1/conversations/{chat}/messages", json={"file_ids": [file["id"]]})
    assert response.status_code == 202
    history = client.get(f"/api/v1/conversations/{chat}/messages").json()
    assert history[0]["content"] == ""
    assert history[0]["attachments"] == [{"id": file["id"], "name": "plain.txt", "size": 5}]


def test_authentication_csrf_and_validation(client):
    assert client.get("/api/v1/me").status_code == 401
    assert client.post("/api/v1/auth/register", headers={"X-Nemo-Client": ""}, json={}).status_code == 403
    assert client.post("/api/v1/auth/register", headers={"Origin": "https://evil.example"}, json={}).status_code == 403
    response = client.post("/api/v1/auth/register", json={"username": "alice", "password": "short"})
    assert response.status_code == 422 and "short" not in response.text
    user = register(client)
    assert client.get("/api/v1/me").json()["id"] == user["id"]
    cookie = client.cookies.get("nemo_session")
    assert "HttpOnly" in client.post("/api/v1/auth/login", json={"username": "alice", "password": PASSWORD}).headers["set-cookie"]
    assert client.post("/api/v1/auth/logout").status_code == 200
    assert client.get("/api/v1/me").status_code == 401
    assert client.get("/api/v1/me", headers={"Authorization": "Bearer " + cookie}).status_code == 200  # another live session


def test_website_cli_same_history_and_token_revocation(client, app):
    user = register(client)
    cid = conversation(client)
    code = client.post("/api/v1/auth/cli/pair-code").json()["code"]
    paired = client.post("/api/v1/auth/cli/pair", json={"code": code})
    assert paired.status_code == 200
    token = paired.json()["access_token"]
    assert client.post("/api/v1/auth/cli/pair", json={"code": code}).status_code == 400
    headers = {**HEADERS, "Authorization": "Bearer " + token}
    task = client.post(f"/api/v1/conversations/{cid}/messages", headers=headers, json={"message": "Из CLI"}).json()
    assert task["status"] == "queued" and task["execution_available"] is False
    assert client.get(f"/api/v1/conversations/{cid}/messages").json()[0]["content"] == "Из CLI"
    assert client.get(f"/api/v1/tasks/{task['task_id']}").json()["source"] == "cli"
    assert client.post(f"/api/v1/tasks/{task['task_id']}/cancel").json()["status"] == "cancelled"
    assert client.post(f"/api/v1/tasks/{task['task_id']}/cancel").json()["status"] == "cancelled"
    with app.state.sessions() as db:
        sessions = db.scalars(select(Session).where(Session.user_id == user["id"])).all()
        assert all(s.token_hash not in (token,) for s in sessions)
    client.delete("/api/v1/auth/cli/sessions")
    assert client.get("/api/v1/me", headers=headers).status_code == 401


def test_ownership_for_history_tasks_files_reminders(client, app):
    register(client)
    cid = conversation(client)
    task = client.post(f"/api/v1/conversations/{cid}/messages", json={"message": "Привет"}).json()["task_id"]
    client.post("/api/v1/files", files={"file": ("AGENTS.md", b"user A instructions")})
    due = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    rid = client.post("/api/v1/reminders", json={"text": "Секрет", "due_at": due, "timezone": "Europe/Moscow"}).json()["id"]
    client.post("/api/v1/auth/logout")
    register(client, "bob")
    assert client.get(f"/api/v1/conversations/{cid}/messages").status_code == 404
    assert client.post(f"/api/v1/conversations/{cid}/messages", json={"message": "hijack"}).status_code == 404
    assert client.get(f"/api/v1/tasks/{task}").status_code == 404
    assert client.post(f"/api/v1/tasks/{task}/cancel").status_code == 404
    assert client.delete(f"/api/v1/reminders/{rid}").status_code == 404
    assert client.get("/api/v1/files").json() == []
    assert client.get("/api/v1/reminders").json() == []


def test_upload_limits_and_filename_safety(client, app):
    register(client)
    for name in ("../AGENTS.md", "folder\\SKILL.md", "x:y"):
        assert client.post("/api/v1/files", files={"file": (name, b"x")}).status_code == 400
    app.state.settings.max_upload = 8
    assert client.post("/api/v1/files", files={"file": ("large.txt", b"123456789")}).status_code == 413
    response = client.post("/api/v1/files", files={"file": ("ok.txt", b"abc")})
    assert response.status_code == 201 and response.json()["size"] == 3


def test_reminders_survive_scheduler_restart_and_deliver_once(client, app):
    user = register(client)
    with app.state.sessions.begin() as db:
        db.add(Reminder(id="past-reminder", user_id=user["id"], text="Встреча", due_at=now() - 10,
                        timezone="Europe/Moscow", recurrence="none", status="active"))
    deliver_due(app.state.sessions)
    deliver_due(app.state.sessions)
    notices = client.get("/api/v1/notifications").json()
    assert len(notices) == 1 and notices[0]["text"] == "Встреча"
    assert client.get("/api/v1/reminders").json()[0]["status"] == "delivered"


def test_recurring_reminder_keeps_local_time_across_dst(client, app):
    user = register(client)
    from zoneinfo import ZoneInfo

    # Force now to the spring DST transition for deterministic calendar arithmetic.
    import api.reminders as module
    fixed = datetime(2026, 3, 29, 8, 30, tzinfo=UTC)
    original = module.now
    module.now = lambda: int(fixed.timestamp())
    try:
        due = datetime(2026, 3, 28, 9, 0, tzinfo=ZoneInfo("Europe/Berlin"))
        with app.state.sessions.begin() as db:
            db.add(Reminder(id="daily", user_id=user["id"], text="Daily", due_at=int(due.timestamp()),
                            timezone="Europe/Berlin", recurrence="daily", status="active"))
        deliver_due(app.state.sessions)
        with app.state.sessions() as db:
            next_time = datetime.fromtimestamp(db.get(Reminder, "daily").due_at, ZoneInfo("Europe/Berlin"))
            assert next_time.hour == 9 and next_time.day == 30
    finally:
        module.now = original


def test_oauth_state_is_bound_to_session_and_one_time(client, app):
    register(client)
    result = client.post("/api/v1/integrations/google/connect")
    query = parse_qs(urlparse(result.json()["url"]).query)
    assert query["code_challenge_method"] == ["S256"]
    state = query["state"][0]
    assert client.get("/api/v1/integrations/google/callback", params={"state": "wrong", "code": "test"}).status_code == 400
    denied = client.get("/api/v1/integrations/google/callback", params={"state": state, "error": "access_denied"}, follow_redirects=False)
    assert denied.status_code == 303
    assert client.get("/api/v1/integrations/google/callback", params={"state": state, "error": "access_denied"}).status_code == 400


def test_credentials_only_available_to_trusted_service(client, app):
    user = register(client)
    key = Fernet(app.state.settings.encryption_key.encode())
    with app.state.sessions.begin() as db:
        db.add(Connection(user_id=user["id"], credentials=key.encrypt(json.dumps({
            "access_token": "secret-access", "refresh_token": "secret-refresh", "expires_at": now() + 3600
        }).encode()).decode()))
    path = f"/internal/v1/users/{user['id']}/google-credentials"
    assert client.post(path).status_code == 401
    response = client.post(path, headers={"Authorization": "Bearer internal-service-key"})
    assert response.json()["access_token"] == "secret-access"
    assert "refresh_token" not in response.text
    assert response.headers["cache-control"] == "no-store"
    assert "secret-access" not in client.get("/api/v1/integrations").text


def test_remote_gateway_identity_trace_and_errors():
    captured = []
    def handler(request):
        captured.append(request)
        if request.url.path.endswith("/files"):
            return httpx.Response(500, json={"secret": "do not leak"})
        return httpx.Response(200, json=[])
    async def run():
        gateway = RemoteGateway("http://execution", "service-secret")
        await gateway.client.aclose()
        gateway.client = httpx.AsyncClient(base_url="http://execution", headers={"Authorization": "Bearer service-secret"}, transport=httpx.MockTransport(handler))
        await gateway.call("GET", "/conversations", "verified-user", request_id="request-1", traceparent="trace")
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as error:
            await gateway.call("GET", "/files", "verified-user")
        assert error.value.status_code == 502 and "do not leak" not in str(error.value.detail)
        await gateway.close()
    asyncio.run(run())
    assert captured[0].headers["x-user-id"] == "verified-user"
    assert captured[0].headers["traceparent"] == "trace"
    assert captured[0].headers["authorization"] == "Bearer service-secret"


def test_production_requires_explicit_gateway():
    with pytest.raises(RuntimeError):
        create_app(Settings(dev_mode=False))


def test_static_and_brand(client):
    response = client.get("/")
    assert response.status_code == 200 and "nemo" in response.text
    assert client.get("/assets/app.js").status_code == 200
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert client.get("/api/v1/health").json()["name"] == "nemo"


def test_internal_reminder_tools_cannot_use_browser_session(client, app):
    user = register(client)
    path = f"/internal/v1/users/{user['id']}/reminders"
    payload = {"text": "Через агента", "due_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(), "timezone": "Europe/Moscow"}
    assert client.post(path, json=payload).status_code == 401
    result = client.post(path, headers={"Authorization": "Bearer internal-service-key"}, json=payload)
    assert result.status_code == 201
    assert client.get("/api/v1/reminders").json()[0]["text"] == "Через агента"


def test_full_oauth_exchange_encrypts_tokens(client, app, monkeypatch):
    user = register(client)
    query = parse_qs(urlparse(client.post("/api/v1/integrations/google/connect").json()["url"]).query)
    real_client = httpx.AsyncClient
    captured = []
    def google(request):
        captured.append(request)
        return httpx.Response(200, json={"access_token": "oauth-secret-access", "refresh_token": "oauth-secret-refresh", "expires_in": 3600})
    monkeypatch.setattr("api.main.httpx.AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(google), **kw))
    response = client.get("/api/v1/integrations/google/callback", params={"state": query["state"][0], "code": "single-use-code"}, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/?calendar=connected"
    assert b"code_verifier=" in captured[0].content
    with app.state.sessions() as db:
        credentials = db.get(Connection, user["id"]).credentials
        assert "oauth-secret" not in credentials
        assert json.loads(Fernet(app.state.settings.encryption_key.encode()).decrypt(credentials.encode()))["refresh_token"] == "oauth-secret-refresh"
    assert client.get("/api/v1/integrations").json()["google"]["connected"] is True


def test_body_limit_rejects_declared_and_chunked_requests(client):
    register(client)
    body = b"x" * 300000
    assert client.post("/api/v1/conversations", content=body, headers={"Content-Type": "application/json"}).status_code == 413
    def chunks():
        yield body[:150000]
        yield body[150000:]
    assert client.post("/api/v1/conversations", content=chunks(), headers={"Content-Type": "application/json"}).status_code == 413


def test_conversation_rename_delete_and_persistence(client, app):
    from api.db import DevRecord
    register(client)
    cid = conversation(client)
    task = client.post(f"/api/v1/conversations/{cid}/messages", json={"message": "История сохраняется"}).json()["task_id"]
    response = client.patch(f"/api/v1/conversations/{cid}", json={"title": "  Новое название  "})
    assert response.status_code == 200 and response.json()["title"] == "Новое название"
    assert client.get("/api/v1/conversations").json()[0]["title"] == "Новое название"
    assert client.get(f"/api/v1/conversations/{cid}/messages").json()[0]["content"] == "История сохраняется"
    for payload in ({}, {"title": "   "}, {"title": "x" * 121}):
        assert client.patch(f"/api/v1/conversations/{cid}", json=payload).status_code == 422
    assert client.delete(f"/api/v1/conversations/{cid}").status_code == 200
    assert client.get("/api/v1/conversations").json() == []
    assert client.get(f"/api/v1/conversations/{cid}/messages").status_code == 404
    assert client.post(f"/api/v1/conversations/{cid}/messages", json={"message": "Нельзя продолжить удалённый чат"}).status_code == 404
    assert client.get(f"/api/v1/tasks/{task}").status_code == 404
    assert client.patch(f"/api/v1/conversations/{cid}", json={"title": "Возврат"}).status_code == 404
    with app.state.sessions() as db:
        assert json.loads(db.get(DevRecord, task).data)["status"] == "cancelled"
        assert json.loads(db.get(DevRecord, cid).data)["deleted_at"] > 0
    client.post("/api/v1/auth/logout")
    client.post("/api/v1/auth/login", json={"username": "alice", "password": PASSWORD})
    assert client.get("/api/v1/conversations").json() == []


def test_cannot_rename_or_delete_another_users_conversation(client):
    register(client)
    cid = conversation(client)
    client.post("/api/v1/auth/logout")
    register(client, "bob")
    assert client.patch(f"/api/v1/conversations/{cid}", json={"title": "Чужое"}).status_code == 404
    assert client.delete(f"/api/v1/conversations/{cid}").status_code == 404
    client.post("/api/v1/auth/logout")
    client.post("/api/v1/auth/login", json={"username": "alice", "password": PASSWORD})
    assert client.get("/api/v1/conversations").json()[0]["title"] == "Мой проект"


def test_pin_is_persistent_owned_and_preserved_by_rename(client):
    register(client)
    cid = conversation(client)
    path = f"/api/v1/conversations/{cid}/pin"
    assert client.patch(path, json={}).status_code == 422
    pinned = client.patch(path, json={"pinned": True})
    assert pinned.status_code == 200 and pinned.json()["pinned"] is True
    assert client.patch(path, json={"pinned": True}).json()["pinned_at"] == pinned.json()["pinned_at"]
    assert client.patch(f"/api/v1/conversations/{cid}", json={"title": "Важный чат"}).json()["pinned"] is True
    client.post("/api/v1/auth/logout")
    register(client, "bob")
    assert client.get("/api/v1/conversations").json() == []
    assert client.patch(path, json={"pinned": False}).status_code == 404
    client.post("/api/v1/auth/logout")
    client.post("/api/v1/auth/login", json={"username": "alice", "password": PASSWORD})
    assert client.get("/api/v1/conversations").json()[0]["pinned"] is True
    assert client.patch(path, json={"pinned": False}).json()["pinned"] is False
    assert client.get("/api/v1/conversations").json()[0]["pinned"] is False
    client.delete(f"/api/v1/conversations/{cid}")
    assert client.patch(path, json={"pinned": True}).status_code == 404
