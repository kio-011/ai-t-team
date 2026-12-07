from __future__ import annotations

import pytest

from nemo_tools.args import optional_bool, optional_int, optional_str, require_str
from nemo_tools.context import ToolContext, tool_handler
from nemo_tools.errors import INVALID_REQUEST, NOT_FOUND, ToolError
from nemo_tools.limits import WRAPPER_MARGIN, Limits, content_budget, json_size


def test_require_str():
    assert require_str({"a": "x"}, "a") == "x"
    for bad in ({}, {"a": None}, {"a": 1}, {"a": ["x"]}):
        with pytest.raises(ToolError) as excinfo:
            require_str(bad, "a")
        assert excinfo.value.code == INVALID_REQUEST


def test_optional_str_default_and_type():
    assert optional_str({}, "a", default=".") == "."
    assert optional_str({"a": None}, "a", default=".") == "."
    assert optional_str({"a": "dir"}, "a", default=".") == "dir"
    with pytest.raises(ToolError):
        optional_str({"a": 3}, "a", default=".")


def test_optional_int_rules():
    assert optional_int({}, "n", default=7) == 7
    assert optional_int({"n": None}, "n", default=7) == 7
    assert optional_int({"n": 3}, "n", minimum=1) == 3
    for bad in ({"n": "3"}, {"n": 3.0}, {"n": True}, {"n": 0}):
        with pytest.raises(ToolError):
            optional_int(bad, "n", minimum=1)


def test_optional_bool_rules():
    assert optional_bool({}, "f") is False
    assert optional_bool({"f": True}, "f") is True
    with pytest.raises(ToolError):
        optional_bool({"f": 1}, "f")


def test_tool_handler_converts_errors_to_results():
    ctx = ToolContext(user_id="u", task_id="t", workdir="/nonexistent")

    @tool_handler
    def raises_tool_error(args, ctx):
        raise ToolError(NOT_FOUND, "нет")

    @tool_handler
    def raises_os_error(args, ctx):
        raise FileNotFoundError(2, "No such file")

    first = raises_tool_error({}, ctx)
    second = raises_os_error({}, ctx)
    assert (first.ok, first.error_code, first.content) == (False, NOT_FOUND, "нет")
    assert (second.ok, second.error_code) == (False, NOT_FOUND)


def test_content_budget_subtracts_other_fields_and_margin():
    limits = Limits()
    plain = content_budget(limits)
    assert plain < limits.max_result_bytes - WRAPPER_MARGIN
    with_metadata = content_budget(limits, {"next_offset": 10**15, "size_bytes": 10**15})
    assert with_metadata < plain


def test_content_budget_keeps_whole_result_under_limit():
    limits = Limits()
    metadata = {"next_offset": 10**15}
    budget = content_budget(limits, metadata)
    import json

    result = {
        "ok": True,
        "content": "x" * (budget - 2),
        "error_code": None,
        "truncated": True,
        "extra_instructions": None,
        "metadata": metadata,
    }
    wrapped = json.dumps({"data": result, "error": None}, ensure_ascii=False)
    assert len(wrapped.encode()) <= limits.max_result_bytes
    assert json_size("x" * (budget - 2)) <= budget


def test_scan_limit_from_env():
    assert Limits.from_env({"NEMO_TOOL_SCAN_MAX_ENTRIES": "5"}).scan_max_entries == 5
