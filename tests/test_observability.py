from __future__ import annotations

import json
import logging

from sqlalchemy import func, select

from observability.analytics import recent_errors, spend_by_day, spend_by_model, spend_summary
from observability.logging import JsonFormatter, bind_context, clear_context
from observability.tracing import current_traceparent, parse_traceparent
from observability.usage import (
    DbUsageRecorder,
    InMemoryUsageRecorder,
    LLMUsage,
)
from storage.models import SpendLogRow


async def test_usage_recorder_and_analytics(session_factory, ids):
    recorder = DbUsageRecorder(session_factory)
    await recorder.record(
        LLMUsage(
            model="qwen2.5",
            prompt_tokens=100,
            completion_tokens=20,
            total_tokens=120,
            cost_usd=0.0012,
            latency_ms=300,
            user_id=ids["user_id"],
            conversation_id=ids["conversation_id"],
            task_id=ids["task_id"],
            trace_id="a" * 32,
        )
    )
    await recorder.record(
        LLMUsage(
            model="embed",
            prompt_tokens=10,
            total_tokens=10,
            status="error",
            error_code="timeout",
        )
    )

    async with session_factory() as session:
        count = (await session.execute(select(func.count(SpendLogRow.id)))).scalar_one()
    assert count == 2

    summary = await spend_summary(session_factory, days=30)
    assert summary["requests"] == 2
    assert summary["total_tokens"] == 130
    assert summary["cost_usd"] == 0.0012
    assert summary["errors"] == 1

    by_model = await spend_by_model(session_factory, days=30)
    assert {item["model"] for item in by_model} == {"qwen2.5", "embed"}

    by_day = await spend_by_day(session_factory, days=30)
    assert len(by_day) == 1
    assert by_day[0]["tokens"] == 130

    errors = await recent_errors(session_factory)
    assert len(errors) == 1
    assert errors[0]["error_code"] == "timeout"


async def test_in_memory_recorder_totals():
    recorder = InMemoryUsageRecorder()
    await recorder.record(LLMUsage(model="a", total_tokens=5, prompt_tokens=5))
    await recorder.record(LLMUsage(model="a", total_tokens=7, status="error"))
    totals = recorder.totals()
    assert totals["requests"] == 2
    assert totals["total_tokens"] == 12
    assert totals["errors"] == 1


def test_json_formatter_redacts_and_adds_context():
    clear_context()
    token = bind_context(
        trace_id="b" * 32,
        request_id="req-1",
        user_id="user-1",
        conversation_id="conv-1",
        task_id="task-1",
    )
    try:
        record = logging.LogRecord(
            name="nemo.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=10,
            msg="Task queued",
            args=(),
            exc_info=None,
        )
        record.api_key = "super-secret"
        record.authorization = "Bearer abc.def"
        payload = json.loads(JsonFormatter("nemo-api").format(record))
    finally:
        clear_context(token)

    assert payload["service"] == "nemo-api"
    assert payload["level"] == "INFO"
    assert payload["message"] == "Task queued"
    assert payload["trace_id"] == "b" * 32
    assert payload["user_id"] == "user-1"
    assert payload["api_key"] == "***"
    assert payload["authorization"] == "***"
    assert payload["timestamp"].endswith("Z")


def test_traceparent_parser():
    valid = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    parsed = parse_traceparent(valid)
    assert parsed is not None
    assert parsed["trace_id"] == "a" * 32
    assert parse_traceparent(None) is None
    assert parse_traceparent("garbage") is None
    assert parse_traceparent("00-" + "0" * 32 + "-" + "b" * 16 + "-01") is None


def test_current_traceparent_is_safe_without_provider():
    assert current_traceparent() is None or isinstance(current_traceparent(), str)
