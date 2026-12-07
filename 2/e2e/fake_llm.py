"""Сценарная «модель» для сквозной проверки: OpenAI-совместимый /v1/chat/completions.

Не умная: по ключевым словам в последнем сообщении пользователя вызывает инструменты
по заранее заданному плану. Нужна, чтобы проверить всё, кроме самой модели:
сайт, очередь, ядро, инструменты участника 2, песочницу и квоту.
"""

from __future__ import annotations

import itertools
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_ids = itertools.count(1)


def _call(name: str, arguments: dict) -> dict:
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": f"call-{next(_ids)}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
            }
        ],
    }


def _text(content: str) -> dict:
    return {"role": "assistant", "content": content}


def _tool_text(message: dict) -> str:
    try:
        payload = json.loads(message["content"])
    except (TypeError, ValueError):
        return str(message.get("content"))
    if payload.get("error"):
        return f"ОШИБКА {payload['error']['code']}: {payload['error']['message']}"
    data = payload.get("data") or {}
    return data.get("stdout") or data.get("content") or json.dumps(data, ensure_ascii=False)


def plan(messages: list[dict]) -> dict:
    last_user = max(i for i, m in enumerate(messages) if m["role"] == "user")
    prompt = messages[last_user]["content"].lower()
    results = [m for m in messages[last_user + 1 :] if m["role"] == "tool"]
    step = len(results)

    if "hello.py" in prompt:
        if step == 0:
            return _call("write_file", {"path": "hello.py", "content": "print('привет из песочницы')\n"})
        if step == 1:
            return _call("run_shell", {"command": "python hello.py"})
        return _text("Готово. Вывод программы: " + _tool_text(results[-1]).strip())
    if "passwd" in prompt:
        if step == 0:
            return _call("read_file", {"path": "../../etc/passwd"})
        return _text("Не удалось: " + _tool_text(results[-1]))
    if "заполни" in prompt:
        if step == 0:
            return _call("run_shell", {"command": "head -c 2000000 /dev/zero > big.bin; echo записано"})
        return _text("Результат: " + _tool_text(results[-1])[:300])
    if "ещё команда" in prompt:
        if step == 0:
            return _call("run_shell", {"command": "echo ok"})
        return _text("Результат: " + _tool_text(results[-1])[:300])
    if "подожди" in prompt:
        if step == 0:
            return _call("run_shell", {"command": "sleep 120", "timeout": 200})
        return _text("недостижимо")
    return _text("Привет! Я Nemo.")


class FakeLLM:
    def __init__(self, port: int = 0) -> None:
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # тишина в консоли
                return

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body)
                message = plan(body["messages"])
                payload = json.dumps(
                    {
                        "model": "fake-model",
                        "choices": [{"message": message, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self) -> FakeLLM:
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
