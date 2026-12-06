"""Структурированные JSON-логи.

Формат согласован с П4:
timestamp, service, level, message, request_id, trace_id, user_id,
conversation_id, task_id. Секреты вычищаются перед сериализацией.
"""

from __future__ import annotations

import json
import logging
import re
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from typing import Any

_LOG_CONTEXT: ContextVar[dict[str, Any] | None] = ContextVar(
    "nemo_log_context", default=None
)

_STANDARD_ATTRS = {
    "name",
    "msg",
    "args",
    "levelname",
    "levelno",
    "pathname",
    "filename",
    "module",
    "exc_info",
    "exc_text",
    "stack_info",
    "lineno",
    "funcName",
    "created",
    "msecs",
    "relativeCreated",
    "thread",
    "threadName",
    "processName",
    "process",
    "taskName",
}

_SECRET_KEY = re.compile(
    r"(password|passwd|secret|token|api[_\-]?key|authorization|refresh|cookie)",
    re.IGNORECASE,
)
_SECRET_VALUE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE)


def bind_context(**fields: Any) -> Token:
    """Добавляет поля во все логи текущей async-задачи."""
    merged = {**(_LOG_CONTEXT.get() or {}), **{k: v for k, v in fields.items() if v is not None}}
    return _LOG_CONTEXT.set(merged)


def clear_context(token: Token | None = None) -> None:
    if token is not None:
        _LOG_CONTEXT.reset(token)
    else:
        _LOG_CONTEXT.set({})


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: ("***" if _SECRET_KEY.search(str(key)) else _redact(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, str):
        return _SECRET_VALUE.sub(r"\1***", value)
    return value


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str) -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC)
            .isoformat()
            .replace("+00:00", "Z"),
            "service": self.service,
            "level": record.levelname,
            "message": record.getMessage(),
            "logger": record.name,
        }
        payload.update(_LOG_CONTEXT.get() or {})
        for key, value in record.__dict__.items():
            if key in _STANDARD_ATTRS or key.startswith("_"):
                continue
            if key not in payload:
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(_redact(payload), ensure_ascii=False, default=str)


def configure_logging(service: str = "nemo", level: str = "INFO") -> None:
    """Идемпотентная настройка корневого логгера."""
    root = logging.getLogger()
    root.setLevel(level.upper())

    for handler in list(root.handlers):
        if getattr(handler, "_nemo_json", False):
            root.removeHandler(handler)

    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter(service))
    handler._nemo_json = True  # type: ignore[attr-defined]
    root.addHandler(handler)

    # Шумные библиотеки - только предупреждения.
    for noisy in ("httpx", "httpcore", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
