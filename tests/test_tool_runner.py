from __future__ import annotations

import base64
import io
import json

import pytest

from runtime.schemas import ToolResult
from runtime.tool_runner import (
    ToolContext,
    ToolRequestError,
    context_from_request,
    decode_request,
    run,
)


def _encoded(payload: dict) -> str:
    return base64.b64encode(json.dumps(payload).encode()).decode()


def test_decode_request():
    raw = _encoded(
        {
            "tool": "read_file",
            "arguments": {"path": "a.txt"},
            "workdir": "/workspace",
            "user_id": "u1",
            "task_id": "t1",
        }
    )
    request = decode_request(raw)
    assert request["tool"] == "read_file"
    assert request["arguments"] == {"path": "a.txt"}
    context = context_from_request(request)
    assert context == ToolContext(user_id="u1", task_id="t1", workdir="/workspace")


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"tool": ""},
        {"tool": "x", "arguments": []},
    ],
)
def test_decode_request_rejects_invalid(payload):
    with pytest.raises(ToolRequestError):
        decode_request(_encoded(payload))


def test_run_success_and_failure():
    def ok_handler(args, ctx):
        assert ctx.workdir == "/workspace"
        return ToolResult.success(f"read {args['path']}")

    stream = io.StringIO()
    code = run(
        {"read_file": ok_handler},
        {"tool": "read_file", "arguments": {"path": "a.txt"}, "workdir": "/workspace"},
        stream=stream,
    )
    assert code == 0
    payload = json.loads(stream.getvalue())
    assert payload["ok"] is True
    assert payload["content"] == "read a.txt"

    stream = io.StringIO()
    code = run({}, {"tool": "missing", "arguments": {}}, stream=stream)
    assert code == 1
    payload = json.loads(stream.getvalue())
    assert payload["ok"] is False
    assert payload["error_code"] == "tool_not_found"


def test_run_wraps_handler_exception():
    def broken(args, ctx):
        raise RuntimeError("boom")

    stream = io.StringIO()
    code = run({"broken": broken}, {"tool": "broken", "arguments": {}}, stream=stream)
    assert code == 1
    payload = json.loads(stream.getvalue())
    assert payload["ok"] is False
    assert payload["error_code"] == "tool_error"
    assert "boom" in payload["content"]
