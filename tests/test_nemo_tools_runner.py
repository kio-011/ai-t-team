from __future__ import annotations

import base64
import io
import json
import subprocess
import sys
from dataclasses import fields
from pathlib import Path

import pytest

from nemo_tools import runner
from nemo_tools.errors import (
    FILE_TOO_LARGE,
    INVALID_REQUEST,
    NOT_FOUND,
    TOOL_ERROR,
    TOOL_NOT_FOUND,
)
from nemo_tools.result import ToolResult
from nemo_tools.runner import RequestError, decode_request, encode_result, main
from runtime.sandbox import DockerSandbox
from runtime.schemas import ToolResult as RuntimeToolResult

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    return root


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("NEMO_STATE_DIR", str(tmp_path / "state"))


def encode(request) -> str:
    return base64.b64encode(json.dumps(request, ensure_ascii=False).encode()).decode("ascii")


def request_for(workspace, tool, arguments=None, **extra):
    return {
        "tool": tool,
        "arguments": arguments or {},
        "workdir": str(workspace),
        "user_id": "11111111-1111-1111-1111-111111111111",
        "task_id": "33333333-3333-3333-3333-333333333333",
        **extra,
    }


def call(workspace, tool, arguments=None, env=None, **extra):
    """Запуск main в процессе: возвращает (код выхода, строки stdout, разобранный ответ)."""
    out = io.StringIO()
    environ = {runner.REQUEST_ENV: encode(request_for(workspace, tool, arguments, **extra))}
    environ.update(env or {})
    code = main(environ, out)
    lines = out.getvalue().splitlines()
    return code, lines, json.loads(lines[-1])


# ------------------------------------------------------------------ decode_request


def test_decode_request_accepts_valid_request():
    raw = encode({"tool": "read_file", "arguments": {"path": "a"}})
    assert decode_request(raw)["arguments"] == {"path": "a"}


def test_decode_request_treats_missing_or_null_arguments_as_empty():
    assert decode_request(encode({"tool": "list_dir"}))["arguments"] == {}
    assert decode_request(encode({"tool": "list_dir", "arguments": None}))["arguments"] == {}


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "%%%не base64%%%",
        base64.b64encode(b"not json").decode(),
        base64.b64encode(b"[1,2]").decode(),
        encode({"arguments": {}}),
        encode({"tool": "   "}),
        encode({"tool": 5}),
        encode({"tool": "read_file", "arguments": ["x"]}),
    ],
)
def test_decode_request_rejects_bad_requests(raw):
    with pytest.raises(RequestError):
        decode_request(raw)


# -------------------------------------------------------------------- main в процессе


def test_successful_call_prints_one_json_line_in_contract_format(workspace):
    (workspace / "a.txt").write_text("привет\nмир\n", encoding="utf-8", newline="")
    code, lines, payload = call(workspace, "read_file", {"path": "a.txt"})
    assert code == 0
    assert len(lines) == 1
    assert payload["ok"] is True and payload["content"] == "привет\nмир\n"
    assert set(payload) == {f.name for f in fields(RuntimeToolResult)}
    assert "\\u" not in lines[0]  # кириллица не экранируется


def test_stdout_can_be_parsed_by_the_sandbox_of_participant_3(workspace):
    _, lines, _ = call(workspace, "list_dir", {})
    parsed = DockerSandbox._parse_tool_payload("\n".join(lines) + "\n")
    assert parsed is not None and parsed["ok"] is True


def test_tool_failure_is_a_result_with_exit_code_one(workspace):
    code, lines, payload = call(workspace, "read_file", {"path": "nope.txt"})
    assert code == 1 and len(lines) == 1
    assert (payload["ok"], payload["error_code"]) == (False, NOT_FOUND)


@pytest.mark.parametrize("tool", ["unknown_tool", "run_shell", "delete_file"])
def test_unknown_tools_are_reported(workspace, tool):
    code, _, payload = call(workspace, tool, {})
    assert code == 1 and payload["error_code"] == TOOL_NOT_FOUND


def test_invalid_request_returns_error_result_with_exit_code_two():
    out = io.StringIO()
    code = main({runner.REQUEST_ENV: "%%%"}, out)
    payload = json.loads(out.getvalue())
    assert code == 2 and payload["error_code"] == INVALID_REQUEST and payload["ok"] is False


def test_missing_request_variable():
    out = io.StringIO()
    code = main({}, out)
    assert code == 2 and json.loads(out.getvalue())["error_code"] == INVALID_REQUEST


def test_handler_exception_becomes_tool_error_and_goes_to_stderr(workspace, monkeypatch, capsys):
    def boom(_args, _ctx):
        raise RuntimeError("секретная подробность")

    monkeypatch.setitem(runner.HANDLERS, "boom", boom)
    code, lines, payload = call(workspace, "boom", {})
    captured = capsys.readouterr()
    assert code == 1 and len(lines) == 1
    assert payload["error_code"] == TOOL_ERROR
    assert "RuntimeError" in payload["content"] and "секретная" not in payload["content"]
    assert "Traceback" in captured.err


def test_limits_are_read_from_environment(workspace):
    code, _, payload = call(
        workspace,
        "write_file",
        {"path": "a.txt", "content": "0123456789"},
        env={"NEMO_WORKSPACE_MAX_FILE_BYTES": "5"},
    )
    assert code == 1 and payload["error_code"] == FILE_TOO_LARGE
    assert not (workspace / "a.txt").exists()


def test_missing_workdir_is_a_result_not_a_crash(tmp_path):
    code, _, payload = call(tmp_path / "does-not-exist", "list_dir", {})
    assert code == 1 and payload["error_code"] == NOT_FOUND


def test_write_returns_changed_paths_through_runner(workspace):
    code, _, payload = call(workspace, "write_file", {"path": "x/y.txt", "content": "данные"})
    assert code == 0
    assert payload["metadata"]["changed_paths"] == ["x/y.txt"]
    assert (workspace / "x/y.txt").read_text(encoding="utf-8") == "данные"


def test_nested_instructions_arrive_in_extra_instructions_field(workspace):
    (workspace / "a").mkdir()
    (workspace / "a/AGENTS.md").write_text("правила a", encoding="utf-8", newline="")
    (workspace / "a/x.txt").write_text("x", encoding="utf-8", newline="")
    _, _, first = call(workspace, "read_file", {"path": "a/x.txt"})
    _, _, second = call(workspace, "read_file", {"path": "a/x.txt"})
    assert "правила a" in first["extra_instructions"]
    assert second["extra_instructions"] is None  # состояние живёт между запусками


def test_internal_calls_work_through_the_runner(workspace):
    (workspace / "AGENTS.md").write_text("корневые правила", encoding="utf-8", newline="")
    (workspace / "skills/demo").mkdir(parents=True)
    (workspace / "skills/demo/SKILL.md").write_text("---\ndescription: демо\n---\n", encoding="utf-8", newline="")
    _, _, instructions = call(workspace, "get_instructions", {})
    _, _, skills = call(workspace, "get_skills_index", {})
    _, _, reset = call(workspace, "reset_instructions", {})
    assert instructions["content"] == "корневые правила"
    assert skills["content"] == "- demo: демо"
    assert reset["ok"] is True


def test_oversized_output_is_replaced_by_an_error(workspace, monkeypatch):
    monkeypatch.setattr(runner, "MAX_STDOUT_BYTES", 200)
    (workspace / "a.txt").write_text("я" * 500, encoding="utf-8", newline="")
    code, lines, payload = call(workspace, "read_file", {"path": "a.txt"})
    assert len(lines) == 1 and payload["error_code"] == TOOL_ERROR
    assert code == 1


def test_encode_result_is_always_a_single_line():
    line = encode_result(ToolResult.success("строка 1\nстрока 2\r\n\"кавычки\""))
    assert "\n" not in line and "\r" not in line
    assert json.loads(line)["content"] == "строка 1\nстрока 2\r\n\"кавычки\""


def test_full_size_read_stays_below_stdout_guard(workspace):
    (workspace / "big.txt").write_text('Ёж "x"\n' * 30_000, encoding="utf-8", newline="")
    _, lines, payload = call(workspace, "read_file", {"path": "big.txt"})
    assert payload["ok"] and len(lines[0].encode()) <= runner.MAX_STDOUT_BYTES


# ----------------------------------------------------------- как запускает песочница


def run_module(module, workspace, tool, arguments, env_extra=None):
    import os

    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONDONTWRITEBYTECODE": "1",
        "NEMO_STATE_DIR": str(workspace.parent / "state"),
        "NEMO_TOOL_REQUEST": encode(request_for(workspace, tool, arguments)),
        **(env_extra or {}),
    }
    return subprocess.run(
        [sys.executable, "-m", module],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_subprocess_roundtrip_write_edit_read(workspace):
    wrote = run_module(
        "nemo_tools.runner", workspace, "write_file", {"path": "n/a.txt", "content": "один два"}
    )
    edited = run_module(
        "nemo_tools.runner",
        workspace,
        "edit_file",
        {"path": "n/a.txt", "old_text": "два", "new_text": "три"},
    )
    read = run_module("nemo_tools.runner", workspace, "read_file", {"path": "n/a.txt"})
    assert [r.returncode for r in (wrote, edited, read)] == [0, 0, 0]
    assert json.loads(read.stdout)["content"] == "один три"
    for process in (wrote, edited, read):
        assert process.stderr == ""  # ни предупреждений, ни трассировок
        assert len(process.stdout.splitlines()) == 1


def test_python_dash_m_package_does_the_same(workspace):
    process = run_module("nemo_tools", workspace, "list_dir", {})
    assert process.returncode == 0 and json.loads(process.stdout)["ok"] is True
    assert process.stderr == ""


def test_subprocess_invalid_request_exit_code(workspace):
    process = run_module(
        "nemo_tools.runner", workspace, "read_file", {}, env_extra={"NEMO_TOOL_REQUEST": "xx"}
    )
    assert process.returncode == 2
    assert json.loads(process.stdout)["error_code"] == INVALID_REQUEST
