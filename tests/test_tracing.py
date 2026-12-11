"""Трассировка OpenTelemetry: родитель из traceparent, спаны инструментов и памяти."""

from __future__ import annotations

import asyncio

import pytest

from agent_core.contracts import ErrorInfo, ExecutionContext, ToolCall, ToolDefinition, ToolResult
from agent_core.tools import ToolExecutor, ToolRegistry
from observability import tracing

pytest.importorskip("opentelemetry.sdk.trace")

from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402
from opentelemetry.trace import StatusCode  # noqa: E402

TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
PARENT_ID = "b7ad6b7169203331"
TRACEPARENT = f"00-{TRACE_ID}-{PARENT_ID}-01"


@pytest.fixture
def exporter(monkeypatch):
    """Подменяет трейсер модуля на SDK-трейсер с записью спанов в память."""
    memory = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(memory))
    monkeypatch.setattr(tracing, "_TRACER", provider.get_tracer("test"))
    return memory


def _by_name(exporter, name):
    return [item for item in exporter.get_finished_spans() if item.name == name]


def test_span_from_traceparent_uses_remote_parent(exporter):
    with tracing.span_from_traceparent("task.run", TRACEPARENT, {"task_id": "t1"}) as current:
        assert current is not None
    (finished,) = _by_name(exporter, "task.run")
    assert f"{finished.context.trace_id:032x}" == TRACE_ID
    assert f"{finished.parent.span_id:016x}" == PARENT_ID
    assert finished.attributes["task_id"] == "t1"


@pytest.mark.parametrize("bad", [None, "", "garbage", "00-" + "0" * 32 + "-" + PARENT_ID + "-01"])
def test_span_from_traceparent_without_valid_header_starts_new_trace(exporter, bad):
    with tracing.span_from_traceparent("task.run", bad):
        pass
    (finished,) = _by_name(exporter, "task.run")
    assert finished.parent is None
    assert f"{finished.context.trace_id:032x}" != TRACE_ID


def test_current_traceparent_matches_active_span(exporter):
    with tracing.span_from_traceparent("http.request", TRACEPARENT):
        value = tracing.current_traceparent()
    assert value is not None
    assert tracing.parse_traceparent(value)["trace_id"] == TRACE_ID


def test_nested_spans_share_trace_and_link_parent(exporter):
    with tracing.span_from_traceparent("task.run", TRACEPARENT):
        with tracing.span("agent.iteration", {"iteration": 1}):
            with tracing.span("llm.call"):
                pass
    task, iteration, llm = (
        _by_name(exporter, "task.run")[0],
        _by_name(exporter, "agent.iteration")[0],
        _by_name(exporter, "llm.call")[0],
    )
    assert {item.context.trace_id for item in (task, iteration, llm)} == {int(TRACE_ID, 16)}
    assert iteration.parent.span_id == task.context.span_id
    assert llm.parent.span_id == iteration.context.span_id


def test_helpers_are_noop_without_tracer(monkeypatch):
    monkeypatch.setattr(tracing, "_TRACER", None)
    monkeypatch.setattr(tracing, "_OTEL_AVAILABLE", False)
    with tracing.span_from_traceparent("x", TRACEPARENT) as current:
        assert current is None
    tracing.set_span_attributes(None, a=1)
    tracing.mark_span_error(None, "boom")
    assert tracing.current_traceparent() is None


def test_set_span_attributes_skips_none_and_stringifies_objects(exporter):
    with tracing.span("probe") as current:
        tracing.set_span_attributes(current, a=1, b=None, c=object, d=True)
    attrs = _by_name(exporter, "probe")[0].attributes
    assert attrs["a"] == 1 and attrs["d"] is True and "b" not in attrs
    assert isinstance(attrs["c"], str)


def test_exception_inside_span_is_recorded(exporter):
    with pytest.raises(ValueError):
        with tracing.span("failing"):
            raise ValueError("secret text must not leak into attributes")
    finished = _by_name(exporter, "failing")[0]
    assert finished.status.status_code == StatusCode.ERROR


def _context() -> ExecutionContext:
    return ExecutionContext("u1", "c1", "t1", "web", asyncio.Event(), traceparent=TRACEPARENT)


async def _executor(handler):
    registry = ToolRegistry()
    registry.register(
        ToolDefinition("probe", "probe", {"type": "object", "properties": {}}, handler)
    )
    return ToolExecutor(registry)


async def test_tool_call_creates_span_and_marks_error(exporter):
    async def ok(arguments, context):
        return ToolResult(data={"x": 1})

    async def broken(arguments, context):
        return ToolResult(error=ErrorInfo("tool_failed", "text for model"))

    with tracing.span_from_traceparent("task.run", TRACEPARENT):
        await (await _executor(ok)).execute(ToolCall("1", "probe", "{}"), _context())
        await (await _executor(broken)).execute(ToolCall("2", "probe", "{}"), _context())

    first, second = _by_name(exporter, "tool.probe")
    assert first.attributes["tool.ok"] is True
    assert first.status.status_code != StatusCode.ERROR
    assert second.attributes["tool.ok"] is False
    assert second.status.status_code == StatusCode.ERROR
    assert f"{first.context.trace_id:032x}" == TRACE_ID


async def test_unknown_tool_name_is_truncated_in_span_name(exporter):
    registry = ToolRegistry()
    executor = ToolExecutor(registry)
    await executor.execute(ToolCall("1", "x" * 500, "{}"), _context())
    names = [item.name for item in exporter.get_finished_spans()]
    assert names == ["tool." + "x" * 64]


async def test_llm_request_propagates_current_span_traceparent(exporter):
    import httpx

    from agent_core.litellm import LiteLLMClient, LiteLLMConfig

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["traceparent"] = request.headers.get("traceparent")
        return httpx.Response(
            200,
            json={
                "model": "m",
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "hi"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = LiteLLMClient(http, LiteLLMConfig("http://llm/v1", "m"))
        with tracing.span_from_traceparent("task.run", TRACEPARENT):
            await client.complete([_message("hello")], traceparent=TRACEPARENT)

    (call,) = _by_name(exporter, "llm.call")
    # traceparent, ушедший к шлюзу, принадлежит спану llm.call, а не строке из задачи
    assert seen["traceparent"] == f"00-{TRACE_ID}-{call.context.span_id:016x}-01"
    assert call.attributes["llm.prompt_tokens"] == 1


def _message(text):
    from agent_core.contracts import Message

    return Message("user", text)
