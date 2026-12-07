"""Полный стек: сайт → очередь → ядро → инструменты участника 2 (песочница подменена)."""

from __future__ import annotations

import json

import httpx
from fastapi.testclient import TestClient

from tests.sandbox_fakes import FakeSandbox
from tests.test_integrated_stack import HEADERS, register, stack, wait_task


def tool_call(call_id, name, arguments):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}


def test_agent_creates_file_in_sandbox_and_follows_uploaded_agents_md(tmp_path, monkeypatch):
    monkeypatch.setenv("NEMO_STATE_DIR", str(tmp_path / "state"))
    requests = []

    def model(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            message = {"role": "assistant", "tool_calls": [
                tool_call("1", "write_file", {"path": "hello.py", "content": "print('привет')\n"}),
                tool_call("2", "read_file", {"path": "hello.py"})]}
        else:
            message = {"role": "assistant", "content": "Файл создан"}
        return httpx.Response(200, json={"model": "integration-model", "choices": [{"message": message}]})

    app, gateway, engine = stack(tmp_path, monkeypatch, model)
    sandbox = FakeSandbox(tmp_path / "workspaces")
    gateway.runtime.sandbox = sandbox
    with TestClient(app, headers=HEADERS) as client:
        user = register(client)
        assert client.post("/api/v1/files", files={"file": ("AGENTS.md", "Всегда отвечай по-русски".encode())}).status_code == 201
        chat = client.post("/api/v1/conversations", json={}).json()["id"]
        task = client.post(f"/api/v1/conversations/{chat}/messages", json={"message": "Создай hello.py"}).json()
        assert wait_task(client, task["task_id"])["status"] == "completed"

        assert (tmp_path / "workspaces" / user["id"] / "hello.py").read_text(encoding="utf-8") == "print('привет')\n"
        names = {tool["function"]["name"] for tool in requests[0]["tools"]}
        assert {"read_file", "write_file", "edit_file", "list_dir", "find_files", "search_text",
                "load_skill", "run_shell", "memory_remember"} <= names
        assert "Всегда отвечай по-русски" in json.dumps(requests[0]["messages"], ensure_ascii=False)
        results = [m for m in requests[1]["messages"] if m["role"] == "tool"]
        assert [m["tool_call_id"] for m in results] == ["1", "2"]
        assert json.loads(results[1]["content"])["data"]["content"] == "print('привет')\n"
        # инструкции и навыки запрошены у песочницы один раз за задачу, а не на каждой итерации
        assert [c["tool"] for c in sandbox.calls].count("get_instructions") == 1
    engine.dispose()


def test_without_docker_chat_works_and_file_tools_are_hidden(tmp_path, monkeypatch):
    requests = []

    def model(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"model": "integration-model", "choices": [{"message": {
            "role": "assistant", "content": "Привет"}}]})

    app, gateway, engine = stack(tmp_path, monkeypatch, model)
    gateway.runtime.sandbox = FakeSandbox(tmp_path / "workspaces", healthy=False)
    with TestClient(app, headers=HEADERS) as client:
        register(client)
        chat = client.post("/api/v1/conversations", json={}).json()["id"]
        task = client.post(f"/api/v1/conversations/{chat}/messages", json={"message": "Привет"}).json()
        assert wait_task(client, task["task_id"])["result"] == "Привет"
        names = {tool["function"]["name"] for tool in requests[0].get("tools", [])}
        assert "read_file" not in names and "run_shell" not in names
        assert "memory_remember" in names
    engine.dispose()
