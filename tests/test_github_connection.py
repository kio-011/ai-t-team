"""Личный токен GitHub пользователя: API, шифрование, изоляция и инструменты задачи."""

from __future__ import annotations

import json
import logging

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from agent_core.contracts import ToolDefinition, ToolResult
from agent_core.mcp import MCPError
from api.config import Settings
from api.db import GithubConnection, User
from api.main import create_app
from tests.sandbox_fakes import FakeSandbox
from tests.test_roles import USER, make_gateway, new_task, tool_call, wait_for

PASSWORD = "a-valid-password-123"
HEADERS = {"X-Nemo-Client": "1"}
TOKEN_A = "github_pat_AAAAAAAAAAAAAAAAAAAAAAAAAA"
TOKEN_B = "github_pat_BBBBBBBBBBBBBBBBBBBBBBBBBB"
KEY = Fernet.generate_key().decode()
REAL_CLIENT = httpx.AsyncClient


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("NEMO_STATE_DIR", str(tmp_path / "state"))


# --- API ----------------------------------------------------------------------


def make_app(tmp_path, monkeypatch, encryption_key=KEY):
    monkeypatch.chdir(tmp_path)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        dev_mode=True,
        encryption_key=encryption_key,
        internal_key="internal-service-key",
    )
    return create_app(settings)


@pytest.fixture
def app(tmp_path, monkeypatch):
    return make_app(tmp_path, monkeypatch)


@pytest.fixture
def client(app):
    with TestClient(app, headers=HEADERS) as client:
        yield client


def register(client, name):
    response = client.post(
        "/api/v1/auth/register", json={"username": name, "password": PASSWORD}
    )
    assert response.status_code == 201, response.text
    return response.json()


def fake_github(monkeypatch, handler):
    monkeypatch.setattr(
        "api.main.httpx.AsyncClient",
        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw),
    )


def github_ok(login="octocat", seen=None):
    def handler(request):
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json={"login": login})

    return handler


def test_connect_validates_with_github_and_stores_encrypted(client, app, monkeypatch, caplog):
    user = register(client, "alice")
    seen = []
    fake_github(monkeypatch, github_ok("alice-gh", seen))
    with caplog.at_level(logging.DEBUG):
        response = client.post("/api/v1/integrations/github", json={"token": TOKEN_A})
    assert response.status_code == 200
    assert response.json() == {"connected": True, "login": "alice-gh"}
    assert TOKEN_A not in response.text
    (request,) = seen
    assert request.url.host == "api.github.com" and request.url.path == "/user"
    assert request.headers["authorization"] == f"Bearer {TOKEN_A}"
    with app.state.sessions() as db:
        record = db.get(GithubConnection, user["id"])
        assert record.login == "alice-gh" and TOKEN_A not in record.credentials
        decrypted = json.loads(Fernet(KEY.encode()).decrypt(record.credentials.encode()))
        assert decrypted == {"token": TOKEN_A}
    assert TOKEN_A not in caplog.text
    status = client.get("/api/v1/integrations").json()["github"]
    assert status == {"configured": True, "connected": True, "login": "alice-gh"}
    assert TOKEN_A not in client.get("/api/v1/integrations").text


def test_connection_is_per_user(client, monkeypatch):
    fake_github(monkeypatch, github_ok("alice-gh"))
    register(client, "alice")
    client.post("/api/v1/integrations/github", json={"token": TOKEN_A})
    client.post("/api/v1/auth/logout")
    register(client, "bob")
    github = client.get("/api/v1/integrations").json()["github"]
    assert github["connected"] is False and github["login"] is None


def test_rejected_token_is_not_stored(client, app, monkeypatch):
    user = register(client, "alice")
    fake_github(monkeypatch, lambda request: httpx.Response(401, json={"message": "Bad credentials"}))
    response = client.post("/api/v1/integrations/github", json={"token": TOKEN_A})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "github_token_invalid"
    assert TOKEN_A not in response.text
    with app.state.sessions() as db:
        assert db.get(GithubConnection, user["id"]) is None


@pytest.mark.parametrize("failure", [httpx.Response(500), httpx.Response(200, json={})])
def test_github_outage_or_odd_answer_gives_502(client, monkeypatch, failure):
    register(client, "alice")
    fake_github(monkeypatch, lambda request: failure)
    response = client.post("/api/v1/integrations/github", json={"token": TOKEN_A})
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "github_unavailable"


def test_network_error_gives_502(client, monkeypatch):
    register(client, "alice")

    def boom(request):
        raise httpx.ConnectError("down")

    fake_github(monkeypatch, boom)
    assert client.post("/api/v1/integrations/github", json={"token": TOKEN_A}).status_code == 502


@pytest.mark.parametrize("token", ["short", "has space " + "x" * 30, "x" * 300, "токен" * 10, ""])
def test_malformed_tokens_are_rejected_before_calling_github(client, monkeypatch, token):
    register(client, "alice")
    calls = []
    fake_github(monkeypatch, github_ok(seen=calls))
    assert client.post("/api/v1/integrations/github", json={"token": token}).status_code == 422
    assert calls == []


def test_reconnect_replaces_token_and_disconnect_removes_it(client, app, monkeypatch):
    user = register(client, "alice")
    fake_github(monkeypatch, github_ok("first"))
    client.post("/api/v1/integrations/github", json={"token": TOKEN_A})
    fake_github(monkeypatch, github_ok("second"))
    client.post("/api/v1/integrations/github", json={"token": TOKEN_B})
    with app.state.sessions() as db:
        record = db.get(GithubConnection, user["id"])
        assert record.login == "second"
        assert json.loads(Fernet(KEY.encode()).decrypt(record.credentials.encode()))["token"] == TOKEN_B
    assert client.delete("/api/v1/integrations/github").json() == {"ok": True}
    assert client.delete("/api/v1/integrations/github").status_code == 200
    with app.state.sessions() as db:
        assert db.get(GithubConnection, user["id"]) is None
    assert client.get("/api/v1/integrations").json()["github"]["connected"] is False


def test_requires_login_and_encryption_key(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch, encryption_key="")
    with TestClient(app, headers=HEADERS) as client:
        assert client.post("/api/v1/integrations/github", json={"token": TOKEN_A}).status_code == 401
        register(client, "alice")
        response = client.post("/api/v1/integrations/github", json={"token": TOKEN_A})
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "encryption_not_configured"
        assert client.get("/api/v1/integrations").json()["github"]["configured"] is False


# --- worker: инструменты задачи под токен пользователя ------------------------


class FakeMCP:
    created: list = []

    def __init__(self, token):
        self.token = token
        self.closed = False
        FakeMCP.created.append(self)

    async def aclose(self):
        self.closed = True


@pytest.fixture
def mcp(monkeypatch):
    FakeMCP.created = []
    state = {"fail": False}

    async def register(client, registry):
        if state["fail"]:
            raise MCPError("mcp_auth", "denied")

        async def ping(arguments, context):
            return ToolResult(data={"seen_by": client.token[-4:]})

        registry.register(
            ToolDefinition("github__ping", "Тестовый инструмент GitHub", {"type": "object"}, ping)
        )
        return ("github__ping",)

    monkeypatch.setattr(
        "api.integrated.github_mcp_client", lambda http, token=None: FakeMCP(token)
    )
    monkeypatch.setattr("api.integrated.register_github_tools", register)
    return state


def save_token(gateway, user_id, token, key=KEY):
    encrypted = Fernet(key.encode()).encrypt(json.dumps({"token": token}).encode()).decode()
    with gateway.auth_sessions.begin() as db:
        db.merge(User(id=user_id, username=f"user-{user_id[:8]}", password_hash="x"))
        db.flush()
        db.merge(GithubConnection(user_id=user_id, login="gh", credentials=encrypted))


def names(agent):
    return {tool.name for tool in agent._executor._registry.definitions()}


def worker(tmp_path, handler=None):
    gateway, engine = make_gateway(
        tmp_path, "worker", handler, sandbox=FakeSandbox(tmp_path / "workspaces", healthy=False)
    )
    gateway.settings.encryption_key = KEY
    return gateway, engine


async def test_user_without_token_uses_shared_agent(tmp_path, mcp):
    gateway, engine = worker(tmp_path)
    try:
        agent, client = await gateway._agent_for(USER)
        assert agent is gateway.agent and client is None
        assert FakeMCP.created == []
    finally:
        await gateway.close()
        engine.dispose()


async def test_user_with_token_gets_own_tools_and_global_github_is_removed(tmp_path, mcp):
    gateway, engine = worker(tmp_path)
    try:
        async def shared(arguments, context):
            return ToolResult(data={})

        gateway.registry.register(ToolDefinition("github__shared", "Общий", {"type": "object"}, shared))
        save_token(gateway, USER, TOKEN_A)
        agent, client = await gateway._agent_for(USER)
        assert agent is not gateway.agent and client is FakeMCP.created[0]
        assert client.token == TOKEN_A
        assert "github__ping" in names(agent)
        assert "github__shared" not in names(agent)  # общий токен не подменяет личный
        assert {"memory_remember", "reminders_create"} <= names(agent)
        assert "github__shared" in names(gateway.agent)  # общий агент не изменился
    finally:
        await gateway.close()
        engine.dispose()


async def test_each_user_gets_only_their_own_token(tmp_path, mcp):
    gateway, engine = worker(tmp_path)
    other = "22222222-2222-2222-2222-222222222222"
    try:
        save_token(gateway, USER, TOKEN_A)
        save_token(gateway, other, TOKEN_B)
        _, first = await gateway._agent_for(USER)
        _, second = await gateway._agent_for(other)
        assert (first.token, second.token) == (TOKEN_A, TOKEN_B)
    finally:
        await gateway.close()
        engine.dispose()


async def test_failed_github_does_not_fall_back_to_shared_tools(tmp_path, mcp):
    gateway, engine = worker(tmp_path)
    try:
        async def shared(arguments, context):
            return ToolResult(data={})

        gateway.registry.register(ToolDefinition("github__shared", "Общий", {"type": "object"}, shared))
        save_token(gateway, USER, TOKEN_A)
        mcp["fail"] = True
        agent, client = await gateway._agent_for(USER)
        assert client is None and FakeMCP.created[0].closed
        assert not {name for name in names(agent) if name.startswith("github__")}
        assert "memory_remember" in names(agent)  # остальное работает
    finally:
        await gateway.close()
        engine.dispose()


async def test_wrong_encryption_key_means_no_personal_github(tmp_path, mcp):
    records = []

    class Collect(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler, logger = Collect(level=logging.WARNING), logging.getLogger("nemo")
    logger.addHandler(handler)
    gateway, engine = worker(tmp_path)
    try:
        save_token(gateway, USER, TOKEN_A, key=Fernet.generate_key().decode())
        agent, client = await gateway._agent_for(USER)
        assert agent is gateway.agent and client is None
        assert any("NEMO_ENCRYPTION_KEY" in text for text in records)
        assert all(TOKEN_A not in text for text in records)
    finally:
        logger.removeHandler(handler)
        await gateway.close()
        engine.dispose()


async def test_task_runs_with_users_github_tools_and_closes_client(tmp_path, mcp):
    requests = []

    def model(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            message = {"role": "assistant", "tool_calls": [tool_call("c1", "github__ping", {})]}
        else:
            message = {"role": "assistant", "content": "готово"}
        return httpx.Response(200, json={"model": "m", "choices": [{"message": message}]})

    gateway, engine = worker(tmp_path, model)
    try:
        save_token(gateway, USER, TOKEN_A)
        await gateway.start()
        _, task = await new_task(gateway, "покажи мои репозитории")
        result = await wait_for(gateway, task["task_id"], {"completed", "failed"})
        assert result["status"] == "completed" and result["result"] == "готово"
        offered = {tool["function"]["name"] for tool in requests[0]["tools"]}
        assert "github__ping" in offered
        tool_message = next(m for m in requests[1]["messages"] if m["role"] == "tool")
        assert json.loads(tool_message["content"])["data"] == {"seen_by": TOKEN_A[-4:]}
        assert TOKEN_A not in json.dumps(requests)  # токен не уходит в модель
        assert FakeMCP.created[0].closed
    finally:
        await gateway.close()
        engine.dispose()


async def test_task_of_user_without_token_has_no_github_tools(tmp_path, mcp):
    requests = []

    def model(request):
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={"model": "m", "choices": [{"message": {"role": "assistant", "content": "ok"}}]},
        )

    gateway, engine = worker(tmp_path, model)
    try:
        await gateway.start()
        _, task = await new_task(gateway)
        await wait_for(gateway, task["task_id"], {"completed", "failed"})
        offered = {tool["function"]["name"] for tool in requests[0]["tools"]}
        assert not {name for name in offered if name.startswith("github__")}
        assert FakeMCP.created == []
    finally:
        await gateway.close()
        engine.dispose()
