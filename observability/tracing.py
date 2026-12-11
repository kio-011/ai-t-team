"""OpenTelemetry-трассировка и W3C traceparent.

Модуль опционален: без установленного extra [otel] функции становятся no-op,
поэтому память и тесты работают на минимальных зависимостях.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

logger = logging.getLogger(__name__)

try:  # pragma: no cover - зависит от окружения
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.trace import Status, StatusCode
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

    _OTEL_AVAILABLE = True
except ImportError:  # pragma: no cover
    trace = None  # type: ignore[assignment]
    Status = StatusCode = TraceContextTextMapPropagator = None  # type: ignore[assignment]
    _OTEL_AVAILABLE = False

_TRACER = None
_PROVIDER_CONFIGURED = False
_TRACEPARENT_RE = re.compile(
    r"^(?P<version>[0-9a-f]{2})-(?P<trace_id>[0-9a-f]{32})-"
    r"(?P<span_id>[0-9a-f]{16})-(?P<flags>[0-9a-f]{2})$"
)


def setup_tracing(
    service_name: str = "nemo",
    endpoint: str | None = None,
    sample_ratio: float = 1.0,
) -> bool:
    """Настраивает TracerProvider. Возвращает True, если OTel доступен."""
    global _TRACER, _PROVIDER_CONFIGURED
    if not _OTEL_AVAILABLE:
        logger.warning("opentelemetry is not installed; tracing disabled")
        return False
    if _PROVIDER_CONFIGURED:
        return True

    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name}),
    )
    if endpoint:
        from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

        provider = TracerProvider(
            resource=Resource.create({"service.name": service_name}),
            sampler=ParentBased(TraceIdRatioBased(sample_ratio)),
        )
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    trace.set_tracer_provider(provider)
    _TRACER = trace.get_tracer(service_name)
    _PROVIDER_CONFIGURED = True
    return True


def get_tracer():
    global _TRACER
    if _TRACER is None and _OTEL_AVAILABLE:
        _TRACER = trace.get_tracer("nemo")
    return _TRACER


@contextmanager
def span(name: str, attributes: dict[str, Any] | None = None) -> Iterator[Any]:
    """span(...) как контекстный менеджер; no-op без OTel."""
    tracer = get_tracer()
    if tracer is None:
        yield None
        return
    with tracer.start_as_current_span(name, attributes=attributes or {}) as current:
        yield current


@contextmanager
def span_from_traceparent(
    name: str,
    traceparent: str | None,
    attributes: dict[str, Any] | None = None,
) -> Iterator[Any]:
    """Спан, дочерний к удалённому родителю из строки W3C traceparent.

    Так worker продолжает трассу, начатую в web: строка traceparent хранится в задаче.
    Без корректного traceparent создаётся корневой спан, без OTel - no-op.
    """
    tracer = get_tracer()
    if tracer is None:
        yield None
        return
    parent = None
    if parse_traceparent(traceparent):
        parent = TraceContextTextMapPropagator().extract({"traceparent": traceparent.strip().lower()})
    with tracer.start_as_current_span(name, context=parent, attributes=attributes or {}) as current:
        yield current


def set_span_attributes(current: Any, **attributes: Any) -> None:
    """Безопасно записывает атрибуты в спан (None и no-op спан допустимы)."""
    if current is None:
        return
    for key, value in attributes.items():
        if value is not None:
            current.set_attribute(key, value if isinstance(value, bool | int | float) else str(value))


def mark_span_error(current: Any, description: str) -> None:
    """Помечает спан ошибкой без исключения (код ошибки, не текст пользователя)."""
    if current is None or Status is None:
        return
    current.set_status(Status(StatusCode.ERROR, description))


def current_traceparent() -> str | None:
    """Формирует W3C traceparent для передачи в Worker/инструменты/LLM."""
    tracer = get_tracer()
    if tracer is None:
        return None
    current = trace.get_current_span()
    ctx = current.get_span_context()
    if not ctx or not ctx.is_valid:
        return None
    flags = "01" if ctx.trace_flags.sampled else "00"
    return f"00-{ctx.trace_id:032x}-{ctx.span_id:016x}-{flags}"


def current_trace_id() -> str | None:
    tracer = get_tracer()
    if tracer is None:
        return None
    ctx = trace.get_current_span().get_span_context()
    if not ctx or not ctx.is_valid:
        return None
    return f"{ctx.trace_id:032x}"


def parse_traceparent(header: str | None) -> dict[str, str] | None:
    """Валидирует входящий traceparent. None - если заголовок некорректен."""
    if not header:
        return None
    match = _TRACEPARENT_RE.match(header.strip().lower())
    if not match:
        return None
    if match.group("trace_id") == "0" * 32 or match.group("span_id") == "0" * 16:
        return None
    return match.groupdict()
