from __future__ import annotations

import json

from nemo_tools.errors import NOT_FOUND, ToolError
from nemo_tools.result import ToolResult
from runtime.schemas import ToolResult as RuntimeToolResult


def test_success_dict_matches_runtime_format():
    ours = ToolResult.success("ok", truncated=True, metadata={"a": 1})
    theirs = RuntimeToolResult.success("ok", truncated=True, metadata={"a": 1})
    assert ours.to_dict() == theirs.to_dict()


def test_failure_dict_matches_runtime_format():
    ours = ToolResult.failure("нет файла", error_code=NOT_FOUND)
    theirs = RuntimeToolResult.failure("нет файла", error_code=NOT_FOUND)
    assert ours.to_dict() == theirs.to_dict()


def test_keys_are_exactly_the_runner_protocol():
    assert set(ToolResult.success("x").to_dict()) == {
        "ok",
        "content",
        "error_code",
        "truncated",
        "extra_instructions",
        "metadata",
    }


def test_from_error():
    result = ToolResult.from_error(ToolError(NOT_FOUND, "нет"))
    assert result.ok is False
    assert result.error_code == NOT_FOUND
    assert result.content == "нет"


def test_to_dict_is_json_serializable_with_cyrillic():
    payload = json.dumps(ToolResult.success("Привет").to_dict(), ensure_ascii=False)
    assert json.loads(payload)["content"] == "Привет"
