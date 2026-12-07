from __future__ import annotations

import asyncio
import json

import pytest

from agent_core.contracts import ExecutionContext, ToolCall
from agent_core.tools import ToolExecutor, ToolRegistry
from integrations.sandbox_tools import (
    SHELL_TOTAL_BUDGET,
    SandboxInstructionLoader,
    clip_middle,
    register_sandbox_tools,
)
from nemo_tools.catalog import TOOL_NAMES, tool_specs
from nemo_tools.limits import json_size
from runtime.errors import QuotaExceeded, SandboxUnavailable
from runtime.schemas import ExecResult
from tests.sandbox_fakes import FakeRuntime, FakeSandbox

USER = "11111111-1111-1111-1111-111111111111"
CORE_LIMIT = 32 * 1024


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("NEMO_STATE_DIR", str(tmp_path / "state"))


@pytest.fixture
def sandbox(tmp_path):
    return FakeSandbox(tmp_path / "workspaces")


@pytest.fixture
def runtime(sandbox):
    return FakeRuntime(sandbox)


@pytest.fixture
def workspace(tmp_path):
    path = tmp_path / "workspaces" / USER
    path.mkdir(parents=True)
    return path


def make_context(task_id="task-1", cancelled=False) -> ExecutionContext:
    event = asyncio.Event()
    if cancelled:
        event.set()
    return ExecutionContext(
        user_id=USER,
        conversation_id="conv-1",
        task_id=task_id,
        source="web",
        cancel_event=event,
        traceparent="00-aaaa-bbbb-01",
    )


def make_executor(runtime, loader=None, specs=None):
    registry = ToolRegistry()
    names = register_sandbox_tools(registry, runtime, specs=specs, loader=loader)
    return ToolExecutor(registry), names


async def run_tool(executor, name, arguments, context=None):
    message = await executor.execute(
        ToolCall("call-1", name, json.dumps(arguments, ensure_ascii=False)),
        context or make_context(),
    )
    assert len(message.content.encode()) <= CORE_LIMIT
    return json.loads(message.content)


# ------------------------------------------------------------------------ регистрация


def test_registers_every_catalog_tool(runtime):
    registry = ToolRegistry()
    names = register_sandbox_tools(registry, runtime)
    assert sorted(names) == sorted(TOOL_NAMES)
    assert {d.name for d in registry.definitions()} == set(TOOL_NAMES)


def test_unavailable_and_foreign_specs_are_skipped(runtime):
    specs = tool_specs()
    specs[0]["available"] = False
    specs[1]["executor"] = "service"
    registry = ToolRegistry()
    names = register_sandbox_tools(registry, runtime, specs=specs)
    assert specs[0]["name"] not in names and specs[1]["name"] not in names
    assert len(names) == len(TOOL_NAMES) - 2


def test_registering_twice_is_an_error(runtime):
    registry = ToolRegistry()
    register_sandbox_tools(registry, runtime)
    with pytest.raises(ValueError):
        register_sandbox_tools(registry, runtime)


# ------------------------------------------------------------- вызов через ToolExecutor


async def test_write_then_read_through_the_core_executor(runtime, workspace, sandbox):
    executor, _ = make_executor(runtime)
    wrote = await run_tool(executor, "write_file", {"path": "notes/a.md", "content": "Привет"})
    assert wrote["error"] is None
    assert wrote["data"]["metadata"]["changed_paths"] == ["notes/a.md"]
    assert (workspace / "notes/a.md").read_text(encoding="utf-8") == "Привет"

    read = await run_tool(executor, "read_file", {"path": "notes/a.md"})
    assert read["data"] == {"content": "Привет", "metadata": read["data"]["metadata"]}
    assert read["data"]["metadata"]["size_bytes"] == len("Привет".encode())


async def test_trusted_context_goes_to_the_runtime_not_model_arguments(runtime, sandbox):
    executor, _ = make_executor(runtime)
    await run_tool(executor, "list_dir", {})
    call = sandbox.calls[-1]
    assert call["user_id"] == USER and call["task_id"] == "task-1"
    assert call["conversation_id"] == "conv-1" and call["traceparent"] == "00-aaaa-bbbb-01"
    assert call["arguments"] == {}


async def test_model_cannot_inject_user_id_through_arguments(runtime, sandbox):
    executor, _ = make_executor(runtime)
    reply = await run_tool(executor, "read_file", {"path": "a", "user_id": "evil"})
    assert reply["data"] is None and reply["error"] is not None
    assert sandbox.calls == []


async def test_tool_error_becomes_error_info_with_code(runtime, workspace):
    executor, _ = make_executor(runtime)
    reply = await run_tool(executor, "read_file", {"path": "missing.txt"})
    assert reply["data"] is None
    assert reply["error"]["code"] == "not_found"


async def test_nested_instructions_reach_the_model_in_tool_result(runtime, workspace):
    (workspace / "docs").mkdir()
    (workspace / "docs/AGENTS.md").write_text("пиши по-русски", encoding="utf-8")
    (workspace / "docs/x.txt").write_text("текст", encoding="utf-8")
    executor, _ = make_executor(runtime)
    first = await run_tool(executor, "read_file", {"path": "docs/x.txt"})
    second = await run_tool(executor, "read_file", {"path": "docs/x.txt"})
    assert "пиши по-русски" in first["data"]["extra_instructions"]
    assert "extra_instructions" not in second["data"]


async def test_big_file_with_instructions_fits_core_limit(runtime, workspace):
    (workspace / "a").mkdir()
    (workspace / "a/AGENTS.md").write_text('"\n' * 4000, encoding="utf-8")
    (workspace / "a/big.txt").write_text('Ёж "кавычки"\n' * 20_000, encoding="utf-8")
    executor, _ = make_executor(runtime)
    reply = await run_tool(executor, "read_file", {"path": "a/big.txt"})
    assert reply["error"] is None and reply["data"]["truncated"] is True
    assert "next_offset" in reply["data"]["metadata"]


# ------------------------------------------------------------------------ ошибки рантайма


async def test_runtime_failure_keeps_its_code(runtime, sandbox):
    sandbox.raises = QuotaExceeded("Квота workspace превышена")
    executor, _ = make_executor(runtime)
    reply = await run_tool(executor, "write_file", {"path": "a", "content": "x"})
    assert reply["error"] == {"code": "quota_exceeded", "message": "Квота workspace превышена"}


async def test_sandbox_unavailable_is_reported_not_raised(runtime, sandbox):
    sandbox.raises = SandboxUnavailable("Docker недоступен")
    executor, _ = make_executor(runtime)
    reply = await run_tool(executor, "list_dir", {})
    assert reply["error"]["code"] == "sandbox_unavailable"


async def test_unexpected_exception_hides_details(runtime, sandbox):
    sandbox.raises = RuntimeError("внутренняя подробность с паролем")
    executor, _ = make_executor(runtime)
    reply = await run_tool(executor, "list_dir", {})
    assert reply["error"]["code"] == "tool_error"
    assert "паролем" not in reply["error"]["message"]


async def test_cancelled_context_never_reaches_the_runtime(runtime, sandbox):
    executor, _ = make_executor(runtime)
    with pytest.raises(asyncio.CancelledError):
        await executor.execute(
            ToolCall("c", "list_dir", "{}"), make_context(cancelled=True)
        )
    assert sandbox.calls == []


async def test_cancellation_inside_the_runtime_propagates(runtime, sandbox):
    sandbox.raises = asyncio.CancelledError()
    executor, _ = make_executor(runtime)
    with pytest.raises(asyncio.CancelledError):
        await executor.execute(ToolCall("c", "list_dir", "{}"), make_context())


# ------------------------------------------------------------------------------ run_shell


async def test_run_shell_maps_arguments_and_context(runtime, sandbox):
    sandbox.shell_result = ExecResult(stdout="привет\n", stderr="", exit_code=0, duration_ms=3)
    executor, _ = make_executor(runtime)
    reply = await run_tool(
        executor, "run_shell", {"command": "echo привет", "cwd": "src", "timeout": 7}
    )
    assert reply["data"] == {"exit_code": 0, "stdout": "привет\n", "stderr": ""}
    call = sandbox.shell_calls[-1]
    assert call["command"] == "echo привет" and call["cwd"] == "src"
    assert call["timeout_seconds"] == 7
    assert call["user_id"] == USER and call["conversation_id"] == "conv-1"


async def test_run_shell_without_optional_arguments(runtime, sandbox):
    executor, _ = make_executor(runtime)
    await run_tool(executor, "run_shell", {"command": "ls"})
    call = sandbox.shell_calls[-1]
    assert call["cwd"] is None and call["timeout_seconds"] is None
    assert call["shell"] == "bash"


async def test_run_shell_selects_powershell(runtime, sandbox):
    executor, _ = make_executor(runtime)
    await run_tool(executor, "run_shell", {"command": "$PSVersionTable.PSVersion", "shell": "powershell"})
    assert sandbox.shell_calls[-1]["shell"] == "powershell"


async def test_run_shell_reports_failure_and_timeout_flags(runtime, sandbox):
    sandbox.shell_result = ExecResult(
        stdout="", stderr="boom", exit_code=124, duration_ms=1000, timed_out=True
    )
    executor, _ = make_executor(runtime)
    reply = await run_tool(executor, "run_shell", {"command": "sleep 99"})
    assert reply["error"] is None
    assert reply["data"]["exit_code"] == 124 and reply["data"]["timed_out"] is True
    assert reply["data"]["stderr"] == "boom"


async def test_huge_shell_output_keeps_head_and_tail_and_fits_core_limit(runtime, sandbox):
    stdout = "начало\n" + "строка вывода\n" * 40_000 + "ИТОГ: 42\n"
    stderr = "e" * 100_000
    sandbox.shell_result = ExecResult(stdout=stdout, stderr=stderr, exit_code=1, duration_ms=9)
    executor, _ = make_executor(runtime)
    reply = await run_tool(executor, "run_shell", {"command": "make"})
    data = reply["data"]
    assert reply["error"] is None and data["truncated"] is True
    assert data["stdout"].startswith("начало") and data["stdout"].endswith("ИТОГ: 42\n")
    assert "пропущена середина" in data["stdout"]
    assert json_size(data["stdout"]) + json_size(data["stderr"]) <= SHELL_TOTAL_BUDGET


# ------------------------------------------------------------------------- clip_middle


def test_clip_middle_keeps_short_text():
    assert clip_middle("коротко", 1000) == ("коротко", False)


@pytest.mark.parametrize("budget", [200, 1000, 5000])
def test_clip_middle_respects_budget_and_keeps_both_ends(budget):
    text = "НАЧАЛО " + 'я"\n' * 5000 + " КОНЕЦ"
    clipped, cut = clip_middle(text, budget)
    assert cut and json_size(clipped) <= budget
    assert clipped.startswith("НАЧАЛО") and clipped.endswith("КОНЕЦ")


# --------------------------------------------------------------------------- загрузчик


async def test_loader_formats_instructions_and_skills(runtime, workspace):
    (workspace / "AGENTS.md").write_text("Отвечай кратко.", encoding="utf-8")
    (workspace / "sub").mkdir()
    (workspace / "sub/AGENTS.md").write_text("вложенный", encoding="utf-8")
    (workspace / "skills/demo").mkdir(parents=True)
    (workspace / "skills/demo/SKILL.md").write_text("---\ndescription: Демо\n---\n", encoding="utf-8")
    parts = await SandboxInstructionLoader(runtime).load(make_context())
    assert len(parts) == 2
    assert "Отвечай кратко." in parts[0] and "AGENTS.md" in parts[0]
    assert "подпапках" in parts[0] and "приоритетнее" in parts[0]
    assert "- demo: Демо" in parts[1] and "load_skill" in parts[1]


async def test_loader_returns_nothing_for_an_empty_workspace(runtime, workspace):
    assert await SandboxInstructionLoader(runtime).load(make_context()) == ()


async def test_loader_calls_the_sandbox_once_per_task(runtime, workspace, sandbox):
    (workspace / "AGENTS.md").write_text("правила", encoding="utf-8")
    loader = SandboxInstructionLoader(runtime)
    for _ in range(5):  # ядро вызывает load на каждой итерации цикла
        await loader.load(make_context("task-1"))
    assert [c["tool"] for c in sandbox.calls] == ["get_instructions", "get_skills_index"]
    await loader.load(make_context("task-2"))
    assert len(sandbox.calls) == 4


async def test_loader_failure_is_cached_and_does_not_break_the_task(runtime, sandbox):
    sandbox.raises = SandboxUnavailable("нет Docker")
    loader = SandboxInstructionLoader(runtime)
    assert await loader.load(make_context()) == ()
    assert await loader.load(make_context()) == ()
    assert len(sandbox.calls) == 1  # повторно в упавшую песочницу не ходим


async def test_loader_propagates_cancellation(runtime, sandbox):
    sandbox.raises = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await SandboxInstructionLoader(runtime).load(make_context())


async def test_disabled_loader_does_not_touch_the_sandbox(runtime, sandbox):
    loader = SandboxInstructionLoader(runtime)
    loader.enabled = False
    assert await loader.load(make_context()) == ()
    await loader.on_compacted(make_context())
    assert sandbox.calls == []


async def test_forget_makes_the_next_load_ask_again(runtime, workspace, sandbox):
    loader = SandboxInstructionLoader(runtime)
    await loader.load(make_context())
    loader.forget("task-1")
    await loader.load(make_context())
    assert len(sandbox.calls) == 4


async def test_cache_is_bounded(runtime, workspace, sandbox):
    loader = SandboxInstructionLoader(runtime, max_cached_tasks=2)
    for index in range(4):
        await loader.load(make_context(f"t{index}"))
    sandbox.calls.clear()
    await loader.load(make_context("t3"))
    assert sandbox.calls == []  # свежие остались
    await loader.load(make_context("t0"))
    assert len(sandbox.calls) == 2  # старый вытеснен


async def test_editing_agents_md_refreshes_the_cache(runtime, workspace):
    (workspace / "AGENTS.md").write_text("версия 1", encoding="utf-8")
    loader = SandboxInstructionLoader(runtime)
    executor, _ = make_executor(runtime, loader=loader)
    assert "версия 1" in (await loader.load(make_context()))[0]
    await run_tool(executor, "write_file", {"path": "AGENTS.md", "content": "версия 2"})
    assert "версия 2" in (await loader.load(make_context()))[0]


async def test_writing_other_files_keeps_the_cache(runtime, workspace, sandbox):
    (workspace / "AGENTS.md").write_text("правила", encoding="utf-8")
    loader = SandboxInstructionLoader(runtime)
    executor, _ = make_executor(runtime, loader=loader)
    await loader.load(make_context())
    await run_tool(executor, "write_file", {"path": "x.txt", "content": "1"})
    sandbox.calls.clear()
    await loader.load(make_context())
    assert sandbox.calls == []


async def test_compaction_resets_nested_state_and_cache(runtime, workspace, sandbox):
    (workspace / "a").mkdir()
    (workspace / "a/AGENTS.md").write_text("правила a", encoding="utf-8")
    (workspace / "a/x.txt").write_text("x")
    loader = SandboxInstructionLoader(runtime)
    executor, _ = make_executor(runtime, loader=loader)
    await loader.load(make_context())
    first = await run_tool(executor, "read_file", {"path": "a/x.txt"})
    assert "extra_instructions" in first["data"]
    assert "extra_instructions" not in (await run_tool(executor, "read_file", {"path": "a/x.txt"}))["data"]

    await loader.on_compacted(make_context())
    again = await run_tool(executor, "read_file", {"path": "a/x.txt"})
    assert "правила a" in again["data"]["extra_instructions"]
    assert sandbox.calls[-2]["tool"] == "reset_instructions"


async def test_run_shell_is_checked_before_it_starts(runtime, sandbox):
    executor, _ = make_executor(runtime)
    await run_tool(executor, "run_shell", {"command": "ls"})
    assert sandbox.checks == [{"user_id": USER, "action": "shell"}]


async def test_run_shell_is_refused_when_the_workspace_is_full(runtime, sandbox):
    from runtime.schemas import OperationCheck

    sandbox.check_result = OperationCheck(
        allowed=False, error_code="quota_exceeded", message="Квота workspace уже заполнена"
    )
    executor, _ = make_executor(runtime)
    reply = await run_tool(executor, "run_shell", {"command": "echo hi"})
    assert reply["error"] == {"code": "quota_exceeded", "message": "Квота workspace уже заполнена"}
    assert sandbox.shell_calls == []  # команда не запускалась


async def test_file_tools_do_not_use_the_shell_precheck(runtime, sandbox):
    executor, _ = make_executor(runtime)
    await run_tool(executor, "list_dir", {})
    assert sandbox.checks == []
