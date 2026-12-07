from __future__ import annotations

import asyncio
import re

import pytest
from jsonschema import Draft202012Validator

from agent_core.contracts import ToolDefinition, ToolResult
from agent_core.tools import ToolRegistry
from nemo_tools import registry
from nemo_tools.catalog import SHELL_TOOL, TOOL_NAMES, tool_specs
from nemo_tools.context import ToolContext

SPEC_KEYS = {"name", "description", "parameters", "executor", "available", "unavailable_reason"}


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.txt").write_text("hello world\n", encoding="utf-8", newline="")
    (root / "skills/demo").mkdir(parents=True)
    (root / "skills/demo/SKILL.md").write_text("---\ndescription: демо\n---\nтекст", encoding="utf-8", newline="")
    return root


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("NEMO_STATE_DIR", str(tmp_path / "state"))


def by_name():
    return {spec["name"]: spec for spec in tool_specs()}


def test_catalog_lists_every_public_tool_and_shell():
    assert set(TOOL_NAMES) == set(registry.HANDLERS) | {SHELL_TOOL}
    assert len(TOOL_NAMES) == len(set(TOOL_NAMES))


def test_internal_calls_are_not_shown_to_the_model():
    assert not set(TOOL_NAMES) & set(registry.INTERNAL_HANDLERS)


def test_specs_have_participant_3_toolspec_shape():
    for spec in tool_specs():
        assert set(spec) == SPEC_KEYS
        assert spec["executor"] == "sandbox"
        assert spec["available"] is True and spec["unavailable_reason"] is None
        assert re.fullmatch(r"[A-Za-z0-9_-]{1,64}", spec["name"])
        assert spec["description"].strip()


def test_schemas_are_valid_strict_and_documented():
    for spec in tool_specs():
        schema = spec["parameters"]
        Draft202012Validator.check_schema(schema)
        assert schema["type"] == "object" and schema["additionalProperties"] is False
        assert set(schema.get("required", [])) <= set(schema["properties"])
        for name, prop in schema["properties"].items():
            assert "type" in prop and prop.get("description"), f"{spec['name']}.{name}"


def test_tool_specs_returns_independent_copies():
    first = tool_specs()
    first[0]["parameters"]["properties"].clear()
    assert tool_specs()[0]["parameters"]["properties"]


def test_core_registry_accepts_the_whole_catalog():
    async def handler(_args, _ctx):
        return ToolResult(data={})

    core = ToolRegistry()
    core.register_many(
        ToolDefinition(s["name"], s["description"], s["parameters"], handler) for s in tool_specs()
    )
    assert {d.name for d in core.definitions()} == set(TOOL_NAMES)


VALID_CALLS = {
    "read_file": [{"path": "a.txt"}, {"path": "a.txt", "offset": 0, "limit": 5}],
    "list_dir": [{}, {"path": ".", "depth": 3}],
    "find_files": [{"pattern": "*.txt"}, {"pattern": "*.md", "path": "skills"}],
    "search_text": [{"query": "hello"}, {"query": "HELLO", "path": ".", "ignore_case": True}],
    "write_file": [{"path": "new/x.txt", "content": ""}, {"path": "b.txt", "content": "данные"}],
    "edit_file": [{"path": "a.txt", "old_text": "world", "new_text": "мир"}],
    "load_skill": [{"name": "demo"}, {"name": "demo", "offset": 0}],
    "run_shell": [{"command": "ls"}, {"command": "ls", "cwd": "skills", "timeout": 5}],
}

INVALID_CALLS = {
    "read_file": [{}, {"path": ""}, {"path": "a", "offset": -1}, {"path": "a", "limit": 0}],
    "list_dir": [{"depth": 4}, {"depth": 0}, {"extra": 1}],
    "find_files": [{}, {"pattern": ""}],
    "search_text": [{}, {"query": ""}, {"query": "x", "ignore_case": "yes"}],
    "write_file": [{"path": "a"}, {"content": "x"}, {"path": "a", "content": 5}],
    "edit_file": [{"path": "a", "old_text": "", "new_text": "x"}, {"path": "a", "old_text": "x"}],
    "load_skill": [{}, {"name": "../x"}, {"name": "a/b"}, {"name": "x" * 65}],
    "run_shell": [{}, {"command": ""}, {"command": "ls", "timeout": 0}, {"command": "ls", "timeout": 601}],
}


def test_every_tool_has_valid_and_invalid_examples():
    assert set(VALID_CALLS) == set(TOOL_NAMES) == set(INVALID_CALLS)


@pytest.mark.parametrize("tool", TOOL_NAMES)
def test_schema_accepts_valid_and_rejects_invalid_calls(tool):
    validator = Draft202012Validator(by_name()[tool]["parameters"])
    for arguments in VALID_CALLS[tool]:
        assert not list(validator.iter_errors(arguments)), (tool, arguments)
    for arguments in INVALID_CALLS[tool]:
        assert list(validator.iter_errors(arguments)), (tool, arguments)


@pytest.mark.parametrize("tool", sorted(registry.HANDLERS))
def test_handlers_accept_everything_the_schema_accepts(tool, workspace):
    ctx = ToolContext(user_id="u", task_id="t", workdir=str(workspace))
    for arguments in VALID_CALLS[tool]:
        result = registry.HANDLERS[tool](dict(arguments), ctx)
        assert result.ok, (tool, arguments, result.content)


@pytest.mark.parametrize("tool", sorted(registry.HANDLERS))
def test_catalog_schema_matches_a_real_core_executor_call(tool, workspace):
    """Ядро проверяет аргументы по схеме каталога, а обработчик выполняет вызов."""
    from agent_core.contracts import ExecutionContext, ToolCall

    ctx = ToolContext(user_id="u", task_id="t", workdir=str(workspace))
    spec = by_name()[tool]

    async def handler(arguments, _context):
        result = registry.HANDLERS[tool](arguments, ctx)
        return ToolResult(data=result.to_dict())

    core = ToolRegistry()
    core.register(ToolDefinition(tool, spec["description"], spec["parameters"], handler))

    from agent_core.tools import ToolExecutor

    executor = ToolExecutor(core)
    context = ExecutionContext(
        user_id="u",
        conversation_id="c",
        task_id="t",
        source="web",
        cancel_event=asyncio.Event(),
    )
    for arguments in VALID_CALLS[tool]:
        import json

        message = asyncio.run(
            executor.execute(ToolCall("call-1", tool, json.dumps(arguments)), context)
        )
        payload = json.loads(message.content)
        assert payload["error"] is None, (tool, arguments, payload)
        assert payload["data"]["ok"] is True
