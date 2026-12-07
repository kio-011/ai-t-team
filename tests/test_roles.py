"""Разделение web и worker: веб без Docker и очереди, worker с песочницей, обмен через БД."""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_core.litellm import LiteLLMClient, LiteLLMConfig
from api import worker
from api.config import Settings
from api.db import Base, database
from api.integrated import IntegratedGateway
from memory.config import Settings as MemorySettings
from runtime.sandbox import DockerSandbox
from tests.sandbox_fakes import FakeSandbox
from tests.test_integrated_stack import HEADERS, register, stack, wait_task

USER = "11111111-1111-1111-1111-111111111111"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("NEMO_STATE_DIR", str(tmp_path / "state"))


def make_gateway(tmp_path, role, handler=None, *, sandbox=None):
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'app.db'}",
        dev_mode=True,
        backend="integrated",
        role=role,
    )
    engine, sessions = database(settings.database_url)
    Base.metadata.create_all(engine)  # таблицы входа, их создаёт веб-часть при запуске
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler or (lambda request: httpx.Response(500)))
    )
    llm = LiteLLMClient(http, LiteLLMConfig("http://llm-gateway/v1", "integration-model", max_retries=0))
    gateway = IntegratedGateway(
        settings,
        sessions,
        llm=llm,
        http_client=http,
        memory_settings=MemorySettings(
            database_url=settings.database_url,
            workspace_root=str(tmp_path / "workspaces"),
            _env_file=None,
        ),
    )
    if sandbox is not None:
        gateway.runtime.sandbox = sandbox
    return gateway, engine


async def new_task(web, message="Привет"):
    chat = await web.call("POST", "/conversations", USER, {"title": "Чат"})
    task = await web.call(
        "POST", f"/conversations/{chat['id']}/messages", USER, {"message": message, "source": "web"}
    )
    return chat, task


def test_standalone_worker_keeps_reminder_and_calendar_tools(tmp_path, monkeypatch):
    requests = []
    due = (datetime.now(UTC) + timedelta(days=1)).isoformat()

    def model(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            message = {"role": "assistant", "tool_calls": [
                tool_call("reminder", "reminders_create", {"text": "После обновления core", "due_at": due, "timezone": "Europe/Moscow"}),
                tool_call("calendar", "external_calendar_list_events", {})]}
        else:
            tool_results = [json.loads(m["content"]) for m in payload["messages"] if m["role"] == "tool"]
            assert tool_results[0]["data"]["text"] == "После обновления core"
            assert tool_results[1]["error"]["code"] == "calendar_not_configured"
            message = {"role": "assistant", "content": "Напоминание создано"}
        return httpx.Response(200, json={"model": "integration-model", "choices": [{"message": message}]})

    app, web, engine = stack(tmp_path, monkeypatch, model)
    web.settings.role = "web"
    agent, agent_engine = make_gateway(tmp_path, "worker", model,
        sandbox=FakeSandbox(tmp_path / "workspaces", healthy=False))
    with TestClient(app, headers=HEADERS) as client:
        register(client)
        chat = client.post("/api/v1/conversations", json={}).json()["id"]
        task = client.post(f"/api/v1/conversations/{chat}/messages", json={"message": "Напомни мне завтра"}).json()
        client.portal.call(agent.start)
        try:
            assert wait_task(client, task["task_id"])["status"] == "completed"
            assert client.get("/api/v1/reminders").json()[0]["text"] == "После обновления core"
            names = {t["function"]["name"] for t in requests[0]["tools"]}
            assert {"reminders_create", "reminders_list", "reminders_cancel", "external_calendar_list_events"} <= names
        finally:
            client.portal.call(agent.close)
    engine.dispose()
    agent_engine.dispose()


async def test_worker_closes_gateway_when_start_fails():
    closed = []

    class BrokenGateway:
        async def start(self):
            raise RuntimeError("startup failed")

        async def close(self):
            closed.append(True)

    with pytest.raises(RuntimeError, match="startup failed"):
        await worker.serve(BrokenGateway(), asyncio.Event())
    assert closed == [True]


async def test_github_403_and_session_close_failure_do_not_stop_agent(tmp_path, monkeypatch):
    from agent_core.mcp import MCPError

    monkeypatch.setenv("GITHUB_MCP_TOKEN", "test-token")
    closed = []

    class RejectedMCP:
        async def aclose(self):
            closed.append(True)
            raise MCPError("mcp_auth", "Session close denied")

    async def rejected(*args):
        raise MCPError("mcp_auth", "GitHub denied access (HTTP 403)")

    monkeypatch.setattr("api.integrated.github_mcp_client", lambda _: RejectedMCP())
    monkeypatch.setattr("api.integrated.register_github_tools", rejected)
    def model(_):
        return httpx.Response(200, json={"model": "integration-model", "choices": [
            {"message": {"role": "assistant", "content": "Still working"}}]})
    gateway, engine = make_gateway(tmp_path, "all", model,
        sandbox=FakeSandbox(tmp_path / "workspaces", healthy=False))
    try:
        await gateway.start()
        assert gateway.github is None and gateway.github_error == "mcp_auth"
        assert gateway.github_retry and not gateway.github_retry.done()
        _, task = await new_task(gateway)
        result = await wait_for(gateway, task["task_id"], {"completed", "failed"})
        assert result["status"] == "completed" and result["result"] == "Still working"
    finally:
        await gateway.close()
        engine.dispose()
    assert closed and gateway.http.is_closed and gateway.github_retry.done()


async def test_github_reconnects_and_closes_http_even_if_session_close_is_denied(tmp_path, monkeypatch):
    from agent_core.contracts import ToolDefinition, ToolResult
    from agent_core.mcp import MCPError

    monkeypatch.setenv("GITHUB_MCP_TOKEN", "test-token")
    attempts = []

    class MCP:
        async def aclose(self):
            raise MCPError("mcp_auth", "Session close denied")

    async def tool(arguments, context):
        return ToolResult(data={})

    async def register(client, registry):
        attempts.append(True)
        if len(attempts) == 1:
            raise MCPError("mcp_timeout", "Temporary failure")
        registry.register(ToolDefinition("github_test", "Test", {"type": "object"}, tool))
        return ("github_test",)

    monkeypatch.setattr("api.integrated.github_mcp_client", lambda _: MCP())
    monkeypatch.setattr("api.integrated.register_github_tools", register)
    gateway, engine = make_gateway(tmp_path, "worker",
        sandbox=FakeSandbox(tmp_path / "workspaces", healthy=False))
    gateway.github_retry_interval = .01
    try:
        await gateway.start()
        deadline = time.monotonic() + 2
        while gateway.github is None and time.monotonic() < deadline:
            await asyncio.sleep(.01)
        assert gateway.github is not None and gateway.github_error is None
        assert len(attempts) == 2
        assert "github_test" in {tool.name for tool in gateway.registry.definitions()}
    finally:
        await gateway.close()
        engine.dispose()
    assert gateway.http.is_closed


async def test_worker_uses_signal_fallback_on_windows(monkeypatch):
    calls = []
    loop = asyncio.get_running_loop()

    def unavailable(*args):
        raise NotImplementedError

    def signal_handler(name, handler):
        calls.append((name, handler))
        return "previous-handler"

    async def run(settings, stop):
        calls[0][1](None, None)
        await asyncio.wait_for(stop.wait(), 1)

    monkeypatch.setattr(loop, "add_signal_handler", unavailable)
    monkeypatch.setattr(worker.signal, "signal", signal_handler)
    monkeypatch.setattr(worker, "run", run)
    await worker._main(Settings())
    assert [handler for _, handler in calls[-2:]] == ["previous-handler", "previous-handler"]


async def wait_for(web, task_id, statuses, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = await web.call("GET", f"/tasks/{task_id}", USER)
        if task["status"] in statuses:
            return task
        await asyncio.sleep(0.05)
    raise AssertionError(f"задача не достигла {statuses}: {task['status']}")


def tool_call(call_id, name, arguments):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}


# --------------------------------------------------------------------------- настройки


def test_default_role_is_all():
    assert Settings().role == "all"


@pytest.mark.parametrize(("raw", "expected"), [("web", "web"), ("WORKER", "worker"), (" all ", "all"), ("", "all")])
def test_role_from_environment(monkeypatch, raw, expected):
    monkeypatch.setenv("NEMO_ROLE", raw)
    assert Settings.from_env().role == expected


def test_unknown_role_is_rejected(monkeypatch):
    monkeypatch.setenv("NEMO_ROLE", "boss")
    with pytest.raises(ValueError, match="NEMO_ROLE"):
        Settings.from_env()


def test_worker_settings_force_the_worker_role(monkeypatch):
    monkeypatch.setenv("NEMO_ROLE", "web")
    assert worker.worker_settings().role == "worker"


# ----------------------------------------------------------------------------- web


async def test_web_role_does_not_run_agent_or_register_sandbox_tools(tmp_path):
    web, engine = make_gateway(tmp_path, "web", sandbox=FakeSandbox(tmp_path / "workspaces"))
    await web.start()
    try:
        assert web.worker is None
        assert {d.name for d in web.registry.definitions()} == {"memory_remember"}
        _, task = await new_task(web)
        await asyncio.sleep(1.0)
        assert (await web.call("GET", f"/tasks/{task['task_id']}", USER))["status"] == "queued"
        cancelled = await web.call("POST", f"/tasks/{task['task_id']}/cancel", USER)
        assert cancelled["status"] == "cancelled"
    finally:
        await web.close()
        engine.dispose()


async def test_web_role_still_handles_files_without_docker(tmp_path):
    web, engine = make_gateway(tmp_path, "web")
    await web.start()
    try:
        saved = await web.call("POST", "/files", USER, upload=("AGENTS.md", b"rules"))
        listed = await web.call("GET", "/files", USER)
        assert saved["name"] == "AGENTS.md" and [f["name"] for f in listed] == ["AGENTS.md"]
        assert (tmp_path / "workspaces" / USER / "AGENTS.md").read_bytes() == b"rules"
    finally:
        await web.close()
        engine.dispose()


# ------------------------------------------------------------------- web + worker


async def test_worker_executes_tasks_created_by_the_web_role_through_the_database(tmp_path):
    requests = []

    def model(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            message = {"role": "assistant", "tool_calls": [
                tool_call("1", "write_file", {"path": "hello.py", "content": "print('привет')\n"})]}
        else:
            message = {"role": "assistant", "content": "Готово"}
        return httpx.Response(200, json={"model": "integration-model", "choices": [{"message": message}]})

    web, web_engine = make_gateway(tmp_path, "web")
    sandbox = FakeSandbox(tmp_path / "workspaces")
    agent, agent_engine = make_gateway(tmp_path, "worker", model, sandbox=sandbox)
    await web.start()
    try:
        _, task = await new_task(web, "Создай hello.py")
        assert (await web.call("GET", f"/tasks/{task['task_id']}", USER))["status"] == "queued"

        await agent.start()
        done = await wait_for(web, task["task_id"], {"completed", "failed"})
        assert done["status"] == "completed" and done["result"] == "Готово"
        assert (tmp_path / "workspaces" / USER / "hello.py").read_text(encoding="utf-8") == "print('привет')\n"
        assert {"read_file", "write_file", "run_shell"} <= {d.name for d in agent.registry.definitions()}
        assert "read_file" not in {d.name for d in web.registry.definitions()}
    finally:
        await agent.close()
        await web.close()
        web_engine.dispose()
        agent_engine.dispose()


async def test_cancel_from_web_reaches_the_running_worker(tmp_path):
    async def slow_model(request):
        await asyncio.sleep(30)
        return httpx.Response(500)

    web, web_engine = make_gateway(tmp_path, "web")
    agent, agent_engine = make_gateway(
        tmp_path, "worker", slow_model, sandbox=FakeSandbox(tmp_path / "workspaces")
    )
    await web.start()
    await agent.start()
    try:
        _, task = await new_task(web)
        await wait_for(web, task["task_id"], {"running"})
        await web.call("POST", f"/tasks/{task['task_id']}/cancel", USER)
        deadline = time.monotonic() + 8
        while agent.running and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert agent.running == {}
        assert (await web.call("GET", f"/tasks/{task['task_id']}", USER))["status"] == "cancelled"
    finally:
        await agent.close()
        await web.close()
        web_engine.dispose()
        agent_engine.dispose()


async def test_worker_without_docker_still_serves_chat_without_file_tools(tmp_path):
    def model(request):
        return httpx.Response(200, json={"model": "integration-model", "choices": [{"message": {
            "role": "assistant", "content": "Привет"}}]})

    web, web_engine = make_gateway(tmp_path, "web")
    agent, agent_engine = make_gateway(
        tmp_path, "worker", model, sandbox=FakeSandbox(tmp_path / "workspaces", healthy=False)
    )
    await web.start()
    await agent.start()
    try:
        _, task = await new_task(web)
        assert (await wait_for(web, task["task_id"], {"completed", "failed"}))["result"] == "Привет"
        assert "read_file" not in {d.name for d in agent.registry.definitions()}
    finally:
        await agent.close()
        await web.close()
        web_engine.dispose()
        agent_engine.dispose()


# ------------------------------------------------------------------------ api.worker


async def test_serve_starts_and_stops_cleanly(tmp_path):
    agent, engine = make_gateway(tmp_path, "worker", sandbox=FakeSandbox(tmp_path / "workspaces"))
    stop = asyncio.Event()
    server = asyncio.create_task(worker.serve(agent, stop))
    await asyncio.sleep(0.3)
    assert agent.worker is not None and not agent.worker.done()
    stop.set()
    await asyncio.wait_for(server, timeout=10)
    assert agent.worker.done()
    engine.dispose()


async def test_check_reports_sandbox_state(tmp_path, monkeypatch):
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'check.db'}", role="worker")

    async def healthy(self):
        return True

    async def broken(self):
        return False

    monkeypatch.setattr(DockerSandbox, "health", healthy)
    assert await worker.check(settings) is True
    monkeypatch.setattr(DockerSandbox, "health", broken)
    assert await worker.check(settings) is False


async def test_check_fails_when_database_is_unreachable(tmp_path, monkeypatch):
    async def healthy(self):
        return True

    monkeypatch.setattr(DockerSandbox, "health", healthy)
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'no-such-dir' / 'x.db'}", role="worker")
    assert await worker.check(settings) is False


def test_check_flag_sets_exit_code(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'c.db'}")
    for healthy, code in ((True, 0), (False, 1)):
        async def health(self, value=healthy):
            return value

        monkeypatch.setattr(DockerSandbox, "health", health)
        assert worker.main(["--check"]) == code


# ---------------------------------------------------------------------------- compose


def test_compose_gives_docker_socket_only_to_the_worker():
    yaml = pytest.importorskip("yaml")
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert "app" not in services

    holders = [
        name for name, svc in services.items()
        if any("docker.sock" in str(volume) for volume in svc.get("volumes", []))
    ]
    assert holders == ["worker"]

    web, agent = services["web"], services["worker"]
    assert web["environment"]["NEMO_ROLE"] == "web" and agent["environment"]["NEMO_ROLE"] == "worker"
    assert web.get("ports") and not agent.get("ports")
    assert agent["command"] == ["python", "-m", "api.worker"]
    assert agent.get("group_add") and not web.get("group_add")


def _expand_defaults(value: str) -> str:
    """Подставляет значения по умолчанию вместо ${VAR:-default}."""
    return re.sub(r"\$\{[A-Za-z_]+:-([^}]*)\}", r"\1", value)


def test_compose_mounts_workspaces_under_the_same_path_on_host_and_in_container():
    yaml = pytest.importorskip("yaml")
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    for name in ("web", "worker"):
        root = _expand_defaults(services[name]["environment"]["NEMO_WORKSPACE_ROOT"])
        mounts = [
            _expand_defaults(v).split(":")
            for v in services[name]["volumes"]
            if "docker.sock" not in v
        ]
        assert mounts == [[root, root]], name
    assert services["worker"]["environment"]["NEMO_SANDBOX_USER"]


def test_compose_worker_and_web_wait_for_migrations():
    yaml = pytest.importorskip("yaml")
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    for name in ("web", "worker"):
        assert services[name]["depends_on"]["memory-migrate"]["condition"] == "service_completed_successfully"


async def test_worker_periodically_removes_idle_sandboxes(tmp_path):
    calls = []
    sandbox = FakeSandbox(tmp_path / "workspaces")
    agent, engine = make_gateway(tmp_path, "worker", sandbox=sandbox)

    async def cleanup(max_idle_seconds=None):
        calls.append(max_idle_seconds)
        return 1

    agent.runtime.cleanup_idle_sandboxes = cleanup
    agent.janitor_interval = 0.05
    await agent.start()
    try:
        deadline = time.monotonic() + 3
        while len(calls) < 2 and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert len(calls) >= 2
    finally:
        await agent.close()
        engine.dispose()
    assert agent.janitor.done()


async def test_janitor_survives_cleanup_errors_and_is_off_for_web_and_without_docker(tmp_path):
    attempts = []
    agent, engine = make_gateway(tmp_path, "worker", sandbox=FakeSandbox(tmp_path / "workspaces"))

    async def broken(max_idle_seconds=None):
        attempts.append(1)
        raise RuntimeError("docker упал")

    agent.runtime.cleanup_idle_sandboxes = broken
    agent.janitor_interval = 0.05
    await agent.start()
    await asyncio.sleep(0.4)
    assert len(attempts) >= 2 and not agent.janitor.done()
    await agent.close()
    engine.dispose()

    web, web_engine = make_gateway(tmp_path, "web")
    await web.start()
    assert web.janitor is None
    await web.close()
    web_engine.dispose()

    nodocker, nd_engine = make_gateway(
        tmp_path, "worker", sandbox=FakeSandbox(tmp_path / "workspaces", healthy=False)
    )
    await nodocker.start()
    assert nodocker.janitor is None
    await nodocker.close()
    nd_engine.dispose()


async def test_worker_backfills_memory_vectors_once_at_start_when_embeddings_are_on(tmp_path):
    calls = []
    agent, engine = make_gateway(tmp_path, "worker", sandbox=FakeSandbox(tmp_path / "workspaces"))

    async def backfill():
        calls.append(1)
        return 3

    agent.memory.long_term.embedder = object()  # эмбеддинги включены
    agent.memory.long_term.backfill_embeddings = backfill
    await agent.start()
    try:
        deadline = time.monotonic() + 3
        while not calls and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert calls == [1]
    finally:
        await agent.close()
        engine.dispose()

    web, web_engine = make_gateway(tmp_path, "web")
    web.memory.long_term.embedder = object()
    await web.start()
    assert web.backfill is None  # веб-часть векторы не считает
    await web.close()
    web_engine.dispose()
